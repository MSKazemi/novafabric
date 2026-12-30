"""Capsule-directory scanner for the offline metrics query index (ADR-0129 P2).

Extracts flat, typed rows from local Run Capsules for the derived query index.
Reuses existing extraction paths (D4 — single definition of each metric):

- **cost** — the recorded ``nova.cost`` extension on model-call records,
  written at capture time by ``cost/`` (ADR-0066); never recomputed here.
- **tokens / latency** — the capsule's ``model-calls.jsonl`` records
  (OTel GenAI semconv fields).
- **scores** — ``scores.jsonl`` via :mod:`novafabric.eval.scores`.

Row semantics (documented, deterministic):

- One :class:`CallRow` per model call, with capsule-level dimensions
  denormalized onto it. A capsule with **zero** model calls contributes one
  synthetic row (``model``/metrics ``None``) so it still counts in
  ``count()`` and status/dimension filters.
- One :class:`ScoreRow` per numeric or boolean score (boolean → 1.0/0.0;
  categorical scores are not aggregatable and are skipped). Score rows carry
  the capsule dimensions but no ``model`` (scores attach to the capsule).
- Dimensions read additively: ``deployment_environment`` (ADR-0126) and
  ``variant`` (ADR-0116 — the block's ``variant_id``) from their top-level
  capsule fields when present, falling back to same-named ``metadata``
  labels; ``asset`` / ``tag`` from ``metadata``; ``log_level`` (ADR-0127)
  from the model-call record, absent ⇒ ``info`` per the spec's
  default-reading rule. Absent dimensions are
  ``None`` and never match a filter predicate.

Reading is strictly read-only: this module never writes to the capsule
directory (ADR-0129 D3).

A capsule that cannot be indexed (no ``created_at``, an unreadable manifest or
record) does not fail the scan of the others. It is left out, logged, and named
in :attr:`IndexRows.unusable` so every consumer can report it
(:func:`unusable_field`).
"""

from __future__ import annotations

import json
import logging
import math
import os
import stat
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, NamedTuple

import yaml

from novafabric._bounded_yaml import top_level_texts
from novafabric._capsule_fs import CapsuleEntryError, read_capsule_file, read_capsule_text
from novafabric._capsule_manifest import (
    MANIFEST_NAMES,
    SEALED_ENVELOPE,
    CapsuleManifestError,
    read_capsule_manifest,
)
from novafabric._utf8 import encodable
from novafabric.capture.record_roles import logical_model_calls
from novafabric.cost.pricing_catalog import measured_tokens, usage_incomplete
from novafabric.eval.score_store import capsule_scores
from novafabric.eval.scores import (
    SCORES_FILENAME,
    ScoreSource,
    ScoreValueType,
    effective_scores,
)
from novafabric.query.errors import QueryIndexError
from novafabric.query.model import LOG_LEVEL_ALIASES, LOG_LEVEL_RANKS

logger = logging.getLogger(__name__)

#: What one damaged capsule can raise while it is scanned.
UNUSABLE_CAPSULE_ERRORS = (QueryIndexError, OSError, ValueError, TypeError, RecursionError)

#: Most ids a result lists for skipped capsules; its ``total`` is never cut.
MAX_LISTED_UNUSABLE = 100

#: Most ids a one-line warning names; a store can hold thousands of damaged ones.
MAX_WARNED_UNUSABLE = 5

_MANIFEST_NAMES = MANIFEST_NAMES

MODEL_CALLS_FILENAME = "model-calls.jsonl"

#: Every capsule file :func:`scan_capsule` opens — the single source of truth for
#: "what this indexer reads". The ADR-0225 row cache derives its change signature
#: from this tuple, so a file added here is covered by the signature and a file
#: read *without* being added here is a stale-answer defect (an append moves
#: neither the directory mtime nor any signed-for file). Extend this whenever the
#: indexer learns to read something new.
INDEXED_FILENAMES: tuple[str, ...] = (
    SEALED_ENVELOPE,
    *_MANIFEST_NAMES,
    MODEL_CALLS_FILENAME,
    SCORES_FILENAME,
)


@dataclass(frozen=True)
class CallRow:
    """One model call (or one synthetic zero-call row) with capsule dims."""

    run_id: str
    created_at: float  # epoch seconds, UTC
    status: str | None
    asset: str | None
    deployment_environment: str | None
    variant: str | None
    log_level: str | None
    tag: str | None
    model: str | None
    model_id: str | None
    cost: float | None
    prompt_tokens: float | None
    completion_tokens: float | None
    total_tokens: float | None
    latency: float | None
    #: Currency of the recorded ``nova.cost`` block (additive, ADR-0131);
    #: ``None`` when no cost was recorded or the record carries no currency.
    cost_currency: str | None = None
    #: ADR-0233 — the capsule tree, as indexed. ``parent_run_id`` is ``None`` for
    #: a top-level capsule (which is what makes it a *root*), and
    #: ``children_expected``/``children_arrived`` are what let a `tree`-scope
    #: result say it is **incomplete** rather than quietly returning fewer
    #: capsules than exist. Absent on a non-distributed capsule, which has no
    #: tree and therefore nothing to be incomplete about.
    parent_run_id: str | None = None
    children_expected: int | None = None
    children_arrived: int | None = None
    orphan_reason: str | None = None
    #: The row of a capsule with no model call. A real call can hold as little (an
    #: imported record, ADR-0428), so its values cannot tell the two apart.
    placeholder: bool = False


@dataclass(frozen=True)
class ScoreRow:
    """One aggregatable eval score with its capsule's dimensions."""

    run_id: str
    created_at: float
    status: str | None
    asset: str | None
    deployment_environment: str | None
    variant: str | None
    log_level: str | None
    tag: str | None
    model: str | None
    model_id: str | None
    name: str
    value: float
    #: ADR-0233 — the same tree fields CallRow carries, so a scope expansion
    #: works identically whether the query aggregates model calls or scores.
    parent_run_id: str | None = None
    children_expected: int | None = None
    children_arrived: int | None = None
    orphan_reason: str | None = None
    #: What an aggregate over ``value`` cannot show (:func:`eval.scores.score_caveats`):
    #: the score's subject, and whether it is a human score imported from another tool.
    subject: str = ""
    imported_human: bool = False


@dataclass(frozen=True)
class UnusableCapsule:
    """A capsule left out of a scan because it cannot be indexed."""

    #: Its directory name: the one thing known even when the manifest is not.
    capsule_id: str
    #: Names local paths, so it is for logs and CLI errors, never an API response.
    reason: str


@dataclass(frozen=True)
class IndexRows:
    """Everything the engine needs to build the derived in-memory index."""

    calls: list[CallRow]
    scores: list[ScoreRow]
    capsule_count: int
    #: Capsules left out, in directory order. ``capsule_count`` excludes them.
    unusable: list[UnusableCapsule] = field(default_factory=list)


def note_unusable(capsule_dir: Path, exc: Exception) -> UnusableCapsule:
    """Record a capsule a scan leaves out; :func:`warn_unusable` says how many."""
    logger.debug("skipped unusable capsule %s: %s", capsule_dir.name, exc)
    return UnusableCapsule(capsule_dir.name, str(exc))


def first_ids(capsule_ids: Sequence[str]) -> str:
    """The first few ids, and how many more there are, for a message."""
    more = len(capsule_ids) - MAX_WARNED_UNUSABLE
    named = ", ".join(capsule_ids[:MAX_WARNED_UNUSABLE])
    return f"{named} and {more} more" if more > 0 else named


def warn_unusable(unusable: Sequence[UnusableCapsule]) -> None:
    """One warning for all the capsules a scan left out."""
    if unusable:
        logger.warning(
            "skipped %d unusable capsule(s): %s (debug logging gives each reason)",
            len(unusable),
            first_ids([u.capsule_id for u in unusable]),
        )


def unusable_field(capsule_ids: Sequence[str]) -> dict[str, Any]:
    """The optional ``unusable_capsules`` result field; nothing when none were skipped."""
    if not capsule_ids:
        return {}
    return {
        "unusable_capsules": {
            "total": len(capsule_ids),
            "capsule_ids": list(capsule_ids[:MAX_LISTED_UNUSABLE]),
        }
    }


def _to_epoch(value: Any, *, source: Path) -> float:
    if not isinstance(value, str) or not value:
        raise QueryIndexError(f"{source}: capsule manifest has no parsable created_at")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise QueryIndexError(f"{source}: invalid created_at {value!r}") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


#: A manifest above this size is not looked into for its dates alone.
_MAX_DATED_MANIFEST_BYTES = 1024 * 1024
_DATE_FIELDS = frozenset({"created_at", "finished_at"})


class ManifestStamp(NamedTuple):
    """The manifest that applies to a capsule, and what changes when it does."""

    name: str
    mtime_ns: int
    ctime_ns: int
    size: int


def manifest_stamp(capsule_dir: str) -> ManifestStamp | None:
    """The manifest :func:`scan_capsule` reads, or ``None``: not a capsule.

    A ``.seal`` that is a file or a link stands for the manifest it hides: it has to
    change the stamp when it appears, or the run is not read again.

    Raises:
        OSError: the directory cannot be looked into.
    """
    for name in (SEALED_ENVELOPE, ".seal", *_MANIFEST_NAMES):
        try:
            st = os.lstat(f"{capsule_dir}/{name}")
        except (FileNotFoundError, NotADirectoryError):
            continue
        if name == ".seal" and stat.S_ISDIR(st.st_mode):
            continue  # no envelope in it: scan_capsule reads the manifest beside it
        return ManifestStamp(name, st.st_mtime_ns, st.st_ctime_ns, st.st_size)
    return None


class RunDates(NamedTuple):
    """When a run started and, if its manifest says so, ended (epoch seconds, UTC)."""

    created: float
    finished: float | None


def run_dates_of(capsule_dir: Path, stamp: ManifestStamp) -> RunDates | None:
    """The dates in the manifest; ``created`` is the ``created_at`` its rows would have.

    A usual YAML manifest is checked but not built, which takes milliseconds: too long
    for each run of a large store. ``None`` when the manifest is too large for this or
    cannot be read: the capsule then has to be scanned, which says what is wrong with it.
    """
    if stamp.size > _MAX_DATED_MANIFEST_BYTES:
        return None
    try:
        found: Mapping[str, Any] | None = None
        if stamp.name.endswith(".yaml"):  # not JSON, or the signed payload of a sealed one
            found = top_level_texts(
                read_capsule_file(
                    capsule_dir, stamp.name, max_bytes=_MAX_DATED_MANIFEST_BYTES
                ).decode("utf-8"),
                _DATE_FIELDS,
            )
        if found is None:
            found = _load_manifest(capsule_dir) or {}
        created = _to_epoch(found.get("created_at"), source=capsule_dir)
    except (*UNUSABLE_CAPSULE_ERRORS, yaml.YAMLError):
        return None
    try:
        return RunDates(created, _to_epoch(found.get("finished_at"), source=capsule_dir))
    except QueryIndexError:
        return RunDates(created, None)


def _opt_str(value: Any) -> str | None:
    if isinstance(value, str) and value:
        # A lone surrogate, which JSON and YAML can spell, cannot be bound by
        # SQLite: one such value would fail the query over the whole store.
        return str(encodable(value))
    return None


def _opt_int(value: Any) -> int | None:
    """Non-negative integer or ``None``. A bool is not an int here.

    ``children_arrived`` of 0 is meaningful — "the parent exists and no child has
    landed yet" — so this must distinguish 0 from absent, which is why it returns
    ``None`` rather than falling back to 0.
    """
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if value >= 0 else None


def _opt_num(value: Any) -> float | None:
    """Finite number as a float, or ``None`` (absent) for anything else.

    JSON readers accept ``NaN``/``Infinity`` and YAML accepts ``.nan``/``.inf``,
    so a record can carry a non-finite amount. It is not a measurement: kept,
    it poisons every aggregate it joins and a ``nova trend`` report then
    emits ``"value": NaN``, which is not valid JSON. An integer too large for
    a float is refused the same way rather than raising ``OverflowError``.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) else None


def _load_manifest(capsule_dir: Path) -> dict[str, Any] | None:
    """The capsule's manifest — the signed payload when sealed (ADR-0251).

    A sealed capsule is indexed from ``.seal/manifest.dsse``, never from an
    on-disk ``capsule.yaml``/``capsule.json`` the seal may not cover: a
    substituted manifest must not change the status, asset or run id served.
    """
    try:
        found = read_capsule_manifest(capsule_dir, operation="nova query")
    except CapsuleManifestError as exc:
        raise QueryIndexError(f"{capsule_dir}: unreadable capsule manifest: {exc}") from exc
    return None if found is None else found.data


def _variant_of(manifest: dict[str, Any], metadata: dict[str, Any]) -> str | None:
    raw = manifest.get("variant", metadata.get("variant"))
    if isinstance(raw, dict):
        # ADR-0116 canonical block: the queryable dimension is variant_id
        # (the read conveniences select by recorded variant_id per the ADR's
        # CLI/API surface). Legacy ad-hoc keys are kept as fallbacks.
        for key in ("variant_id", "variant", "name", "id"):
            found = _opt_str(raw.get(key))
            if found is not None:
                return found
        return None
    return _opt_str(raw)


def _log_level_of(record: dict[str, Any]) -> str:
    raw = record.get("log_level")
    if isinstance(raw, str):
        level = LOG_LEVEL_ALIASES.get(raw.lower(), raw.lower())
        if level in LOG_LEVEL_RANKS:
            return level
    return "info"  # ADR-0127: readers treat an absent log_level as info


def _model_call_rows(capsule_dir: Path, dims: dict[str, Any]) -> list[CallRow]:
    path = capsule_dir / MODEL_CALLS_FILENAME
    rows: list[CallRow] = []
    records: list[dict[str, Any]] = []
    if path.is_file() or path.is_symlink():
        try:
            text = read_capsule_text(capsule_dir, MODEL_CALLS_FILENAME, operation="nova query")
        except CapsuleEntryError as exc:
            raise QueryIndexError(f"{path}: not read: {exc}") from exc
        # "\n" only: a JSON string may hold a raw U+2028.
        for line_no, raw in enumerate(text.split("\n"), start=1):
            line = raw.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except ValueError as exc:
                raise QueryIndexError(f"{path}:{line_no}: invalid model-call record") from exc
            if not isinstance(record, dict):
                raise QueryIndexError(f"{path}:{line_no}: model-call record is not an object")
            records.append(record)
    # ADR-0305: one row per logical call; the wire hook's transport records
    # under an SDK call would otherwise double count() and skew latency.
    if records:
        for record in logical_model_calls(records):
            model = _opt_str(record.get("gen_ai.response.model")) or _opt_str(
                record.get("gen_ai.request.model")
            )
            # NULL, not 0, for a count the provider did not report.
            prompt_count, completion_count = measured_tokens(record)
            prompt = _opt_num(prompt_count)
            completion = _opt_num(completion_count)
            total: float | None
            if (prompt is None and completion is None) or usage_incomplete(record):
                total = None  # part of a call's tokens is not its total
            else:
                total = (prompt or 0.0) + (completion or 0.0)
            cost_block = record.get("nova.cost")
            cost = _opt_num(cost_block.get("amount")) if isinstance(cost_block, dict) else None
            currency = (
                _opt_str(cost_block.get("currency")) if isinstance(cost_block, dict) else None
            )
            rows.append(
                CallRow(
                    **dims,
                    log_level=_log_level_of(record),
                    model=model,
                    model_id=model,
                    cost=cost,
                    prompt_tokens=prompt,
                    completion_tokens=completion,
                    total_tokens=total,
                    latency=_opt_num(record.get("duration_ms")),
                    cost_currency=currency if cost is not None else None,
                )
            )
    if not rows:
        # Synthetic zero-call row: the capsule still exists for count()/filters.
        rows.append(
            CallRow(
                **dims,
                log_level="info",
                model=None,
                model_id=None,
                cost=None,
                prompt_tokens=None,
                completion_tokens=None,
                total_tokens=None,
                latency=None,
                placeholder=True,
            )
        )
    return rows


def _score_rows(capsule_dir: Path, dims: dict[str, Any]) -> list[ScoreRow]:
    try:
        scores = capsule_scores(capsule_dir)
    except ValueError as exc:
        raise QueryIndexError(f"{capsule_dir}: invalid scores.jsonl: {exc}") from exc
    rows: list[ScoreRow] = []
    for score in effective_scores(scores):  # a correction replaces what it supersedes
        if score.value_type is ScoreValueType.NUMERIC and isinstance(score.value, (int, float)):
            value = float(score.value)
        elif score.value_type is ScoreValueType.BOOLEAN:
            value = 1.0 if score.value else 0.0
        else:  # categorical — not aggregatable
            continue
        rows.append(
            ScoreRow(**dims, log_level=None, model=None, model_id=None,
                     name=str(encodable(score.name)), value=value,
                     subject=str(encodable(score.subject)),
                     imported_human=score.imported and score.source is ScoreSource.HUMAN)
        )
    return rows


def scan_capsule(capsule_dir: Path) -> tuple[list[CallRow], list[ScoreRow]] | None:
    """Scan one capsule directory into index rows.

    Returns ``None`` when the directory carries no capsule manifest (it is
    not a capsule); raises :class:`QueryIndexError` when the capsule is
    present but unreadable/malformed. Extraction is the single definition
    shared by ``nova query`` (ADR-0129) and ``nova trend`` (ADR-0131).
    """
    manifest = _load_manifest(capsule_dir)
    if manifest is None:
        return None
    metadata_raw = manifest.get("metadata")
    metadata: dict[str, Any] = metadata_raw if isinstance(metadata_raw, dict) else {}
    run_id = _opt_str(manifest.get("run_id")) or str(encodable(capsule_dir.name))
    dims: dict[str, Any] = {
        "run_id": run_id,
        "created_at": _to_epoch(manifest.get("created_at"), source=capsule_dir),
        "status": _opt_str(manifest.get("status")),
        "asset": _opt_str(manifest.get("asset", metadata.get("asset"))),
        "deployment_environment": _opt_str(
            manifest.get("deployment_environment", metadata.get("deployment_environment"))
        ),
        "variant": _variant_of(manifest, metadata),
        "tag": _opt_str(metadata.get("tag")),
        # ADR-0233. Read from the manifest, which is already in
        # INDEXED_FILENAMES, so the cache's change signature covers them with no
        # new file to sign for. A capsule that is not part of a distributed run
        # simply has none of these, and is its own root.
        "parent_run_id": _opt_str(manifest.get("parent_run_id")),
        "children_expected": _opt_int(manifest.get("children_expected")),
        "children_arrived": _opt_int(manifest.get("children_arrived")),
        "orphan_reason": _opt_str(manifest.get("orphan_reason")),
    }
    return _model_call_rows(capsule_dir, dims), _score_rows(capsule_dir, dims)


def find_capsule(capsule_dir: str | Path, run_id: str) -> Path | None:
    """Locate the capsule for *run_id* under *capsule_dir*, or ``None``.

    Uses the same rule :func:`scan_capsule_dir` does — every immediate subdirectory carrying a
    manifest is one capsule — so a caller that needs a *single* capsule's files does not have to
    re-derive what a capsule is. A second definition would eventually disagree with this one
    about which directories count.

    The manifest's ``run_id`` wins over the directory name, which is only the fallback the
    scanner already uses.

    Another capsule with an unreadable manifest does not stop the search.

    Raises:
        QueryIndexError: *capsule_dir* is not a directory, the capsule named *run_id* has
            an unreadable manifest, or no capsule matched and some could not be read.
    """
    base = Path(capsule_dir)
    if not base.is_dir():
        raise QueryIndexError(f"capsule directory not found: {base}")
    unread: list[str] = []
    for child in sorted(base.iterdir()):
        if child.is_symlink() or not child.is_dir():
            continue  # a scan never lists a linked entry (novafabric._capsule_fs)
        try:
            manifest = _load_manifest(child)
        except QueryIndexError:
            if child.name == run_id:
                raise
            unread.append(child.name)
            continue
        if manifest is None:
            continue
        if (_opt_str(manifest.get("run_id")) or child.name) == run_id:
            return child
    if unread:
        raise QueryIndexError(
            f"no readable capsule for run {run_id!r} under {base}; "
            f"{len(unread)} capsule(s) could not be read and may be it: "
            f"{', '.join(unread[:MAX_LISTED_UNUSABLE])}"
        )
    return None


def scan_capsule_dir(capsule_dir: str | Path) -> IndexRows:
    """Scan a local capsule directory into index rows.

    Every immediate subdirectory containing a manifest — the signed payload of
    ``.seal/manifest.dsse`` for a sealed capsule, else ``capsule.yaml`` /
    ``capsule.json`` — is one capsule; anything else is ignored. A capsule with an
    unreadable manifest or record is left out and named in ``unusable`` — never
    a silent wrong answer (ADR-0129 D3), and never a failure for the whole
    directory. An empty or capsule-free directory yields zero rows (not an
    error).
    """
    calls: list[CallRow] = []
    score_rows: list[ScoreRow] = []
    capsule_count = 0
    unusable: list[UnusableCapsule] = []
    for found_calls, found_scores in each_capsule(capsule_dir, unusable):
        capsule_count += 1
        calls.extend(found_calls)
        score_rows.extend(found_scores)
    return IndexRows(
        calls=calls, scores=score_rows, capsule_count=capsule_count, unusable=unusable
    )


def each_capsule(
    capsule_dir: str | Path, unusable: list[UnusableCapsule]
) -> Iterator[tuple[list[CallRow], list[ScoreRow]]]:
    """:func:`scan_capsule_dir`, a capsule at a time; one left out goes to *unusable*."""
    for _folder, scanned in each_capsule_folder(capsule_dir, unusable):
        yield scanned


def each_capsule_folder(
    capsule_dir: str | Path, unusable: list[UnusableCapsule]
) -> Iterator[tuple[Path, tuple[list[CallRow], list[ScoreRow]]]]:
    """:func:`each_capsule`, with the folder each capsule was read from."""
    base = Path(capsule_dir)
    if not base.is_dir():
        raise QueryIndexError(f"capsule directory not found: {base}")
    for child in sorted(base.iterdir()):
        if child.is_symlink() or not child.is_dir():
            continue  # a scan never lists a linked entry (novafabric._capsule_fs)
        try:
            scanned = scan_capsule(child)
        except UNUSABLE_CAPSULE_ERRORS as exc:
            unusable.append(note_unusable(child, exc))
            continue
        if scanned is not None:
            yield child, scanned
    warn_unusable(unusable)
