"""Replay workspace read surface: what a replay of this run would do (issue #269).

``GET /api/runs/{run_id}/replayability`` returns, for one run, the two answers
the dashboard's Replay workspace needs before anyone replays anything:

- ``current`` -- what a **strict** ``mocked`` replay would do with the capsule,
  classified now by this server's ``novafabric`` with
  :func:`novafabric.replay._replayability_summary.assess_streams` over the same members
  ``assess_capsule`` reads: the same predicates ``nova replay`` and
  ``nova replay --dry-run`` use (except that no entry file a capsule names is read
  here, so such an adapter capsule is ``entry_not_verifiable``). Nothing is executed
  and nothing is written.
- ``recorded`` -- the capsule's own ``replayability.json``, the prediction the
  capturing version wrote (absent for capsules written before it existed). Kept
  apart from ``current`` because ``nova replay`` never reads it.

``dashboard_modes`` says which replay modes the dashboard itself can start. It
lists only the modes whose ``POST /api/runs/{run_id}/replay/...`` route exists,
and none of those runs the captured command: ``mocked`` and ``intervention``
re-execute the workload, so the dashboard never starts them and the workspace
shows their command to copy instead. A test pins this against the mounted routes.
``mode_access`` adds, per startable mode, the scope its ``POST`` route requires
(read from :data:`novafabric.serve.authz.ROUTE_SCOPES`) and whether the calling
credential holds it, so the dashboard can say why it cannot start one. It is a
hint: the ``POST`` route enforces the scope itself.

``recorded_replays`` lists the replay results already written for this run --
``replay_result.yaml`` files whose ``replay_of_run_id`` is the run, found in the
top-level directories of ``$NOVAFABRIC_HOME/replays`` (the default of
``nova replay``) and of the capsule's parent directory (where the dashboard's own
replay routes write). Each carries the recorded ``fidelity`` block verbatim (the
verdict is never recomputed or upgraded here), the served / live / refused counters,
and, for a mocked replay, one row per call from the replay capsule beside the result:
``served`` from the capsule, or the placeholder the replay wrote (``live``,
``refused``, ``unmatched``). Only names, ids and surfaces are returned -- never a
request, a response or tool arguments. The scan, each file and the rows are bounded;
directories past the scan bound are counted (``recorded_replays_dirs_not_scanned``), and
only a result in a directory named after its ``replay_id`` is listed.

Read-only and fail-open per answer: an error classifying the capsule, or a
malformed ``replayability.json``, is reported in ``current_error`` /
``recorded_error`` rather than failing the request. Every member read is bounded
by :data:`MAX_MEMBER_BYTES`. A call stream above it is **not classified** (a
prefix of the stream would give wrong counts): ``current`` is ``None`` and
``current_over_limit`` names the member, its size and the bound, so the user can
run ``nova replay <capsule> --dry-run`` instead. The handler is a plain ``def``:
FastAPI runs it in its threadpool, so the file reads never block the event loop.
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from novafabric._bounded_yaml import YamlLimitError
from novafabric._capsule_fs import (
    CapsuleEntryError,
    CapsuleLinkError,
    CapsuleSpecialFileError,
    capsule_roots_held,
    check_capsule_root_pins,
    open_capsule_file,
    pin_capsule_root,
)
from novafabric.serve import off_loop
from novafabric.serve.capsule_loader import load_capsule_manifest
from novafabric.serve.safe_errors import client_error_text

logger = logging.getLogger(__name__)

#: Replay modes the dashboard can start, by the name the workspace uses. ``True``
#: only for modes with a ``POST /api/runs/{run_id}/replay/<route>`` endpoint, none
#: of which re-runs the captured command. ``mocked`` and ``intervention`` execute
#: the workload: never started from the dashboard (copy the CLI command instead).
DASHBOARD_STARTABLE_MODES: Final[Mapping[str, bool]] = {
    "forensic": True,
    "dry_run": True,
    "semantic": True,
    "exact": True,
    "mocked": False,
    "intervention": False,
}

#: The ``POST`` route suffix each startable mode uses.
MODE_ROUTE: Final[Mapping[str, str]] = {
    "forensic": "forensic",
    "dry_run": "dry-run",
    "semantic": "semantic",
    "exact": "exact",
}

#: Longest error text returned; the message is redacted before it is cut.
_MAX_ERROR_CHARS: Final[int] = 300

#: Bound on each capsule member this route reads (the call streams, ``replay.yaml``,
#: ``replayability.json``) -- the bound the evidence detail route puts on a member.
MAX_MEMBER_BYTES: Final[int] = 16 * 1024 * 1024

_MODEL_CALLS: Final[str] = "model-calls.jsonl"
_TOOL_CALLS: Final[str] = "tool-calls.jsonl"
_OPERATION: Final[str] = "nova serve replayability"


class OverLimit(BaseModel):
    """A member too large for the dashboard to classify; nothing was classified."""

    member: str
    size_bytes: int
    max_bytes: int


class _OverLimitError(Exception):
    def __init__(self, info: OverLimit) -> None:
        super().__init__(info.member)
        self.info = info


class ModeAccess(BaseModel):
    """Whether the calling credential may start one mode from the dashboard."""

    required_scope: str | None
    held_scope: str | None
    permitted: bool


#: Bound on one ``replay_result.yaml`` read while scanning for this run's replays.
MAX_RESULT_BYTES: Final[int] = 1024 * 1024
#: Bound on each replay-capsule call stream read for per-call provenance. A served
#: record holds the full recorded call, so the bound is lower than the capsule's.
MAX_REPLAY_STREAM_BYTES: Final[int] = 4 * 1024 * 1024
#: Directories examined per scanned root, newest name first (replay ids are ULIDs). The
#: rest are counted in ``recorded_replays_dirs_not_scanned``: a replay among them is not found.
MAX_SCANNED_DIRS: Final[int] = 2000
#: Bytes read from the end of a larger result first. ``replay_result.yaml`` is written with
#: sorted keys, so ``replay_of_run_id`` sits in its last, small keys; a tail naming another
#: run settles the file without reading the rest. Without the key there, the whole file is read.
RESULT_TAIL_BYTES: Final[int] = 16 * 1024
#: Replay results returned, newest first; the rest are counted in ``recorded_replays_not_listed``.
MAX_LISTED_REPLAYS: Final[int] = 10
#: Per-call rows returned per replay; the rest are counted in ``calls_not_listed``.
MAX_CALL_ROWS: Final[int] = 200

#: Most ``network_observation_gaps`` listed per result (the set the replay writes is closed).
MAX_LISTED_GAPS: Final[int] = 32

_RESULT_FILE: Final[str] = "replay_result.yaml"
_REPLAY_CAPSULE_FILE: Final[str] = "capsule.yaml"
_PLACEHOLDER_EXT: Final[str] = "io.novafabric.replay_placeholder"
_REPLAY_SURFACE_EXT: Final[str] = "io.novafabric.replay_surface"

#: Top-level result counters copied as recorded (ADR-0300 / ADR-0319); absent stays absent.
_RESULT_COUNTERS: Final[tuple[str, ...]] = (
    "model_calls_mocked",
    "model_calls_available",
    "model_calls_unmatched",
    "model_calls_not_servable",
    "tool_calls_mocked",
    "tool_calls_available",
    "tool_calls_recorded",
    "tool_calls_live",
    "tool_calls_unmatched",
)
#: ``replay_contract`` counters copied as recorded: what was not served, or not observed.
_CONTRACT_COUNTERS: Final[tuple[str, ...]] = (
    "model_calls_live",
    "model_calls_blocked",
    "tool_calls_refused",
    "tool_calls_not_interceptable",
    "network_connections_live",
    "network_connections_unserved",
    "child_processes_unobserved",
)
#: Counters left out when the result says the network was not observed.
_NETWORK_COUNTERS: Final[tuple[str, ...]] = (
    "network_connections_live",
    "network_connections_unserved",
)

CallProvenanceKind = Literal["served", "live", "refused", "unmatched", "unknown"]
CallsState = Literal["present", "absent", "invalid", "over_limit"]
ComparisonState = Literal["available", "not_openable", "no_capsule"]


class CallProvenance(BaseModel):
    """One call of a mocked replay, as its replay capsule recorded it."""

    stream: Literal["model", "tool"]
    #: ``served``: the recorded record was served from the capsule. ``live`` /
    #: ``refused`` / ``unmatched``: the replay's placeholder value, verbatim in kind.
    #: ``unknown``: a placeholder value this server does not know (shown, not guessed).
    provenance: CallProvenanceKind
    placeholder: str | None = None
    call_id: str | None = None
    #: Tool name, or the requested model name (never the request or response).
    name: str | None = None
    provider: str | None = None
    surface: str | None = None
    mutation_class: str | None = None


class ReplayComparison(BaseModel):
    """Whether ``GET /api/diff`` answers for the run and this replay, and if not, why."""

    #: ``not_openable``: the capsule exists, so ``nova diff`` with its path still works.
    #: ``no_capsule``: there is nothing to compare.
    state: ComparisonState
    #: A sentence for the user; ``None`` when ``available``.
    reason: str | None = None


class RecordedReplay(BaseModel):
    """One replay result already written for this run (read, never recomputed)."""

    replay_id: str
    replay_dir: str
    mode: str | None = None
    status: str | None = None
    start_time: str | None = None
    end_time: str | None = None
    exit_code: int | None = None
    divergence_reason: str | None = None
    #: The result's ``fidelity`` block exactly as written; ``None`` when it has none
    #: (modes other than ``mocked``, or a result older than the verdict).
    fidelity: dict[str, Any] | None = None
    #: ``replay_contract.network_observation_coverage`` as written. A ``faithful`` verdict
    #: beside ``partial`` or ``none`` was recorded before coverage decided the verdict.
    network_observation_coverage: str | None = None
    network_observation_gaps: list[str] = []
    #: Recorded counters (see :data:`_RESULT_COUNTERS` / :data:`_CONTRACT_COUNTERS`).
    counts: dict[str, int | None] = {}
    calls: list[CallProvenance] = []
    calls_state: CallsState = "absent"
    calls_not_listed: int = 0
    calls_error: str | None = None
    #: ``None`` when it was not determined (:func:`replayability_view` without a resolver).
    comparison: ReplayComparison | None = None


def replays_root() -> Path:
    """``$NOVAFABRIC_HOME/replays``, resolved per request (no import-time IO)."""
    from novafabric._paths import default_replays_dir  # noqa: PLC0415

    return default_replays_dir()


#: Modes that run the command again and write a capsule beside their result.
_CAPSULE_MODES: Final[frozenset[str]] = frozenset({"mocked", "intervention"})


def replay_path(replay_id: str) -> Path | None:
    """The real directory *replay_id* under :func:`replays_root` that holds a capsule.

    File checks only; :func:`replay_capsule` reads what the capsule says it is.
    """
    from novafabric._safe_path import is_safe_path_segment  # noqa: PLC0415

    if not is_safe_path_segment(replay_id):
        return None
    cdir = replays_root() / replay_id
    return cdir if not cdir.is_symlink() and (cdir / _REPLAY_CAPSULE_FILE).is_file() else None


def replay_capsule(replay_id: str) -> tuple[Path, str] | None:
    """``(directory, source run id)`` of the replay capsule *replay_id*, or ``None``.

    Only a real directory of that name directly under :func:`replays_root`, whose
    manifest carries the same ``run_id`` and names the run it replayed. The caller
    decides whether that run is one it may show.
    """
    from novafabric import _bounded_yaml  # noqa: PLC0415

    cdir = replay_path(replay_id)
    if cdir is None:
        return None
    try:
        text = _read_bounded(cdir / _REPLAY_CAPSULE_FILE, MAX_RESULT_BYTES)
        manifest = None if text is None else _bounded_yaml.safe_load(text)
    except Exception:  # noqa: BLE001 -- an unusable manifest names no replay
        logger.debug("unusable replay capsule %r", replay_id, exc_info=True)
        return None
    if not isinstance(manifest, dict) or manifest.get("run_id") != replay_id:
        return None
    source = manifest.get("replay_of_run_id")
    if manifest.get("replay_mode") not in _CAPSULE_MODES or not isinstance(source, str):
        return None
    return cdir, source


def _no_capsule_reason(doc: dict[str, Any]) -> str:
    """Why the replay result *doc* has no capsule beside it."""
    mode, status = doc.get("mode"), doc.get("status")
    if status == "dry_run":
        return "a dry run executes nothing, so there is no replay to compare"
    if mode not in _CAPSULE_MODES:
        named = f"a {mode} replay" if mode in MODE_ROUTE else "this kind of replay"
        return f"{named} does not run the command again, so there is no replay to compare"
    if status == "aborted":
        return "the replay was refused and kept no replay capsule"
    if status == "failure":
        return "the replay failed and kept no replay capsule"
    return (
        "there is no replay capsule beside this result: it is still being written, was "
        "removed, or the result is from an earlier release"
    )


def _comparison(
    replay_dir: Path, doc: dict[str, Any], opens: Callable[[str], Path]
) -> ReplayComparison:
    """Whether *opens*, the lookup ``GET /api/diff`` uses, finds this replay's capsule."""
    try:
        _member_size(replay_dir / _REPLAY_CAPSULE_FILE)  # in the held directory
    except (FileNotFoundError, NotADirectoryError):
        return ReplayComparison(state="no_capsule", reason=_no_capsule_reason(doc))
    except OSError:
        pass  # something is there: the lookup says what
    try:
        # The same directory, not another capsule with that id.
        if opens(replay_dir.name).samefile(replay_dir):
            return ReplayComparison(state="available")
        reason = "another capsule in this server's store has the same id"
    except HTTPException as exc:
        reason = (
            "its replay capsule holds a link or a special file"
            if exc.status_code == 403
            else "its replay capsule is damaged, or is outside the directories this server reads"
        )
    except OSError:
        reason = "its replay capsule cannot be read"
    return ReplayComparison(
        state="not_openable", reason=f"this server cannot open the comparison: {reason}"
    )


def _candidate_dirs(root: Path) -> tuple[list[Path], int]:
    """Real (non-link) child directories of *root*, newest name first, bounded.

    Returns ``(dirs, not_scanned)``: the directories past :data:`MAX_SCANNED_DIRS`
    are counted, never silently dropped.
    """
    try:
        with os.scandir(root) as it:
            names = [e.name for e in it if e.is_dir(follow_symlinks=False)]
    except OSError:
        return [], 0
    names.sort(reverse=True)
    kept = names[:MAX_SCANNED_DIRS]
    return [root / n for n in kept], len(names) - len(kept)


_RUN_ID_LINE: Final[re.Pattern[str]] = re.compile(
    r"^replay_of_run_id:[ \t]*['\"]?([^'\"\r\n]*?)['\"]?[ \t]*$", re.MULTILINE
)


_PLAIN_ID: Final[re.Pattern[str]] = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


def _read_result_text(path: Path, run_id: str) -> str | None:
    """The text of the result at *path* unless it is plainly not a replay of *run_id*.

    ``None`` when absent, not a regular file, over :data:`MAX_RESULT_BYTES`, or when a
    bounded tail read already names another run. Opened without following a link, and
    only in the directory that is held.
    """
    try:
        handle = open_capsule_file(path.parent, path.name, operation=_OPERATION)
    except (OSError, CapsuleEntryError):
        return None
    with handle:
        fd = handle.fileno()
        try:
            size = os.fstat(fd).st_size
            if size > MAX_RESULT_BYTES:
                return None
            # Only a plain id is compared on the raw line; any other is settled by YAML.
            if size > RESULT_TAIL_BYTES and _PLAIN_ID.fullmatch(run_id):
                os.lseek(fd, size - RESULT_TAIL_BYTES, os.SEEK_SET)
                tail = os.read(fd, RESULT_TAIL_BYTES).decode("utf-8", errors="replace")
                named = _RUN_ID_LINE.search(tail)
                if named is not None and named.group(1) != run_id:
                    return None
                os.lseek(fd, 0, os.SEEK_SET)
            chunks: list[bytes] = []
            remaining = MAX_RESULT_BYTES + 1
            while remaining > 0:
                chunk = os.read(fd, min(remaining, 1024 * 1024))
                if not chunk:
                    break
                chunks.append(chunk)
                remaining -= len(chunk)
            data = b"".join(chunks)
        except OSError:
            return None
    if len(data) > MAX_RESULT_BYTES:  # grew while being read
        return None
    return data.decode("utf-8", errors="replace")


def _member_size(path: Path) -> int | None:
    """The size of the file at *path*, opened in the directory that is held.

    ``None`` for a link or what is not a regular file. Never by name alone: a
    directory swapped in would be measured, or show the file as absent.

    Raises:
        CapsuleRootChangedError: the held directory is not the one there.
        FileNotFoundError: there is no such file.
    """
    try:
        with open_capsule_file(path.parent, path.name, operation=_OPERATION) as handle:
            return os.fstat(handle.fileno()).st_size
    except (CapsuleLinkError, CapsuleSpecialFileError):
        return None


def _read_bounded(path: Path, limit: int) -> str | None:
    """*path* as text, ``None`` when absent or not a regular file; raises over *limit*."""
    from novafabric._capsule_fs import read_required_capsule_member  # noqa: PLC0415

    try:
        size = _member_size(path)
    except (FileNotFoundError, NotADirectoryError):
        return None
    if size is None:
        return None
    if size > limit:
        raise _OverLimitError(OverLimit(member=path.name, size_bytes=size, max_bytes=limit))
    return read_required_capsule_member(path, operation=_OPERATION, max_bytes=limit)


def _int_or_none(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _str_or_none(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _counts(result: dict[str, Any]) -> dict[str, int | None]:
    contract = result.get("replay_contract")
    contract = contract if isinstance(contract, dict) else {}
    out: dict[str, int | None] = {}
    for key in _RESULT_COUNTERS:
        if key in result:
            out[key] = _int_or_none(result[key])
    unobserved = contract.get("network_observed") is False
    for key in _CONTRACT_COUNTERS:
        if unobserved and key in _NETWORK_COUNTERS:
            continue  # the recorded 0 counts nothing: shown, it reads as "none seen"
        if key in contract:
            out[key] = _int_or_none(contract[key])
    return out


def _call_row(stream: Literal["model", "tool"], record: Any) -> CallProvenance | None:
    if not isinstance(record, dict):
        return None
    ext = record.get("extensions")
    ext = ext if isinstance(ext, dict) else {}
    placeholder = ext.get(_PLACEHOLDER_EXT)
    provenance: CallProvenanceKind
    if placeholder is None:
        provenance = "served"
    elif placeholder in ("live", "refused", "unmatched"):
        provenance = placeholder
    else:
        provenance = "unknown"
    if stream == "model":
        call_id = _str_or_none(record.get("model_call_id"))
        name = _str_or_none(record.get("gen_ai.request.model"))
        provider = _str_or_none(record.get("gen_ai.system"))
    else:
        call_id = _str_or_none(record.get("tool_call_id"))
        name = _str_or_none(record.get("tool_name"))
        provider = _str_or_none(record.get("tool_provider"))
    return CallProvenance(
        stream=stream,
        provenance=provenance,
        placeholder=None if placeholder is None else str(placeholder)[:64],
        call_id=call_id,
        name=name,
        provider=provider,
        surface=_str_or_none(ext.get(_REPLAY_SURFACE_EXT)),
        mutation_class=_str_or_none(record.get("mutation_class")) if stream == "tool" else None,
    )


def _calls(replay_dir: Path) -> tuple[list[CallProvenance], CallsState, int, str | None]:
    """Per-call provenance from a mocked replay's capsule, or why there is none."""

    from novafabric import _bounded_yaml  # noqa: PLC0415

    try:
        manifest_text = _read_bounded(replay_dir / _REPLAY_CAPSULE_FILE, MAX_RESULT_BYTES)
        if manifest_text is None:
            return [], "absent", 0, None
        manifest = _bounded_yaml.safe_load(manifest_text)
        if not isinstance(manifest, dict) or manifest.get("replay_mode") != "mocked":
            # An intervention's counterfactual capsule holds substituted streams,
            # not what the replay served: no per-call provenance to show.
            return [], "absent", 0, None
        from novafabric.replay._replayability_summary import parse_jsonl  # noqa: PLC0415

        rows: list[CallProvenance] = []
        # A line that is not JSON, or JSON that is not a record, is still a line of
        # the stream: it is counted as not listed, never dropped, so the listing
        # cannot look complete while missing calls (A23).
        unreadable = 0
        streams: tuple[tuple[Literal["model", "tool"], str], ...] = (
            ("model", _MODEL_CALLS),
            ("tool", _TOOL_CALLS),
        )
        for stream, member in streams:
            text = _read_bounded(replay_dir / member, MAX_REPLAY_STREAM_BYTES)
            records, bad_lines = parse_jsonl(text)
            unreadable += bad_lines
            for record in records:
                row = _call_row(stream, record)
                if row is not None:
                    rows.append(row)
                else:
                    unreadable += 1
    except _OverLimitError as over:
        info = over.info
        message = (
            f"{info.member} is {info.size_bytes} bytes, over the {info.max_bytes}-byte bound "
            "this view reads; no call was listed"
        )
        return [], "over_limit", 0, message
    except Exception as exc:  # noqa: BLE001 -- unusable member: reported, never a 500
        return [], "invalid", 0, _error_text(exc, "the replay's call streams")
    not_listed = max(0, len(rows) - MAX_CALL_ROWS) + unreadable
    return rows[:MAX_CALL_ROWS], "present", not_listed, None


def _parse_result(path: Path, run_id: str) -> dict[str, Any] | None:
    """The result at *path* when it is a replay of *run_id*; ``None`` otherwise.

    A replay result lives in a directory named after its ``replay_id`` (the replay
    engine writes ``<base>/<replay_id>/replay_result.yaml``); a ``replay_result.yaml``
    anywhere else -- inside a capsule, say -- is not listed.
    """
    import yaml  # noqa: PLC0415

    from novafabric import _bounded_yaml  # noqa: PLC0415

    text = _read_result_text(path, run_id)
    if text is None or run_id not in text:  # cheap filter before parsing
        return None
    try:
        doc = _bounded_yaml.safe_load(text)
    except yaml.YAMLError:
        return None
    if not isinstance(doc, dict) or doc.get("replay_of_run_id") != run_id:
        return None
    if doc.get("replay_id") != path.parent.name:
        return None
    return doc


def _recorded_replay(
    replay_dir: Path, doc: dict[str, Any], opens: Callable[[str], Path] | None = None
) -> RecordedReplay:
    from novafabric.capture.secrets import redact_secrets_in_text  # noqa: PLC0415

    calls, calls_state, not_listed, calls_error = _calls(replay_dir)
    fidelity = doc.get("fidelity")
    contract = doc.get("replay_contract")
    contract = contract if isinstance(contract, dict) else {}
    gaps = contract.get("network_observation_gaps")
    reason = _str_or_none(doc.get("divergence_reason"))
    if reason is not None:
        reason = redact_secrets_in_text(reason)[:_MAX_ERROR_CHARS]
    return RecordedReplay(
        replay_id=_str_or_none(doc.get("replay_id")) or replay_dir.name,
        replay_dir=str(replay_dir),
        mode=_str_or_none(doc.get("mode")),
        status=_str_or_none(doc.get("status")),
        start_time=_str_or_none(doc.get("start_time")),
        end_time=_str_or_none(doc.get("end_time")),
        exit_code=_int_or_none(doc.get("exit_code")),
        divergence_reason=reason,
        fidelity=fidelity if isinstance(fidelity, dict) else None,
        network_observation_coverage=_str_or_none(contract.get("network_observation_coverage")),
        network_observation_gaps=[str(g)[:64] for g in gaps[:MAX_LISTED_GAPS]]
        if isinstance(gaps, list) else [],
        counts=_counts(doc),
        calls=calls,
        calls_state=calls_state,
        calls_not_listed=not_listed,
        calls_error=calls_error,
        comparison=None if opens is None else _comparison(replay_dir, doc, opens),
    )


@dataclass
class RecordedReplays:
    """What :func:`recorded_replays` found for one run."""

    listed: list[RecordedReplay] = field(default_factory=list)
    #: Matching results beyond :data:`MAX_LISTED_REPLAYS`.
    not_listed: int = 0
    #: Directories past :data:`MAX_SCANNED_DIRS` per root: never examined.
    dirs_not_scanned: int = 0
    error: str | None = None


def recorded_replays(
    run_id: str, roots: list[Path], opens: Callable[[str], Path] | None = None
) -> RecordedReplays:
    """Replay results of *run_id* under *roots*, newest first.

    *opens* is the lookup ``GET /api/diff`` uses; with it each result says whether
    that route can compare it with the run.
    """
    try:
        seen: set[Path] = set()
        found: list[tuple[str, Path, tuple[int, int], dict[str, Any]]] = []
        not_scanned = 0
        for root in roots:
            try:
                key = root.resolve()
            except OSError:
                continue
            if key in seen:
                continue
            seen.add(key)
            dirs, skipped = _candidate_dirs(root)
            not_scanned += skipped
            for child in dirs:
                try:
                    # A directory swapped after the scan is refused, not followed.
                    there = os.lstat(child)
                    identity = (there.st_dev, there.st_ino)
                    with capsule_roots_held(child, tell_outer=False):
                        pin_capsule_root(child, identity)
                        doc = _parse_result(child / _RESULT_FILE, run_id)
                except (OSError, CapsuleEntryError):
                    continue
                if doc is not None:
                    found.append((str(doc.get("start_time") or ""), child, identity, doc))
        found.sort(key=lambda item: (item[0], item[1].name), reverse=True)
        listed: list[RecordedReplay] = []
        for _, d, identity, doc in found[:MAX_LISTED_REPLAYS]:
            try:
                with capsule_roots_held(d, tell_outer=False):
                    # The directory whose result was read, not what the name means now.
                    pin_capsule_root(d, identity)
                    replay = _recorded_replay(d, doc, opens)
                    # The lookup inside holds what the name means then: pin it back.
                    pin_capsule_root(d, identity)
                    check_capsule_root_pins(operation=_OPERATION)
            except CapsuleEntryError:
                continue  # replaced since its result was read
            listed.append(replay)
        return RecordedReplays(
            listed=listed,
            not_listed=max(0, len(found) - MAX_LISTED_REPLAYS),
            dirs_not_scanned=not_scanned,
        )
    except Exception as exc:  # noqa: BLE001 -- reported to the user, never a 500
        return RecordedReplays(error=_error_text(exc, "the recorded replays"))


class ReplayabilityResponse(BaseModel):
    """Body of ``GET /api/runs/{run_id}/replayability``."""

    run_id: str
    #: Strict-mocked prediction computed now (``novafabric.replayability/1``).
    current: dict[str, Any] | None = None
    current_error: str | None = None
    #: Set when a member is over :data:`MAX_MEMBER_BYTES` (``current`` is then ``None``).
    current_over_limit: OverLimit | None = None
    #: The capsule's ``replayability.json`` as written at capture.
    recorded: dict[str, Any] | None = None
    recorded_state: Literal["present", "absent", "invalid"]
    recorded_error: str | None = None
    dashboard_modes: dict[str, bool]
    #: Per startable mode: the scope its route requires and whether the caller holds it.
    mode_access: dict[str, ModeAccess] = {}
    #: Replay results already written for this run, newest first (read, never recomputed).
    recorded_replays: list[RecordedReplay] = []
    #: Matching results beyond :data:`MAX_LISTED_REPLAYS`.
    recorded_replays_not_listed: int = 0
    #: Directories never examined (past :data:`MAX_SCANNED_DIRS` per root): when non-zero,
    #: an older replay of this run may exist and not be listed.
    recorded_replays_dirs_not_scanned: int = 0
    recorded_replays_error: str | None = None
    #: ``invalid`` or ``digest_mismatch`` when the capsule's seal does not verify; else absent.
    seal_status: str | None = None
    seal_reason: str | None = None


def _error_text(exc: BaseException, what: str) -> str:
    # The text of an OSError or a parser names server files: it goes to the log only.
    # A bounded-YAML refusal names no file and tells the user why nothing is listed.
    return client_error_text(
        exc,
        where=f"reading {what}",
        message=str(exc) if isinstance(exc, YamlLimitError) else None,
    )


def _read_member(cdir: Path, name: str) -> str | None:
    """*name* as text, ``None`` when absent; bounded, never following a link.

    A regular file above the bound raises :class:`_OverLimitError` before it is
    opened; the bounded read then refuses a file that grew past it meanwhile, and
    an unusable member (a link, FIFO, directory) raises as ``nova replay`` does.
    """
    from novafabric._capsule_fs import read_required_capsule_member  # noqa: PLC0415

    try:
        size = _member_size(cdir / name)
    except FileNotFoundError:
        return None
    if size is not None and size > MAX_MEMBER_BYTES:
        raise _OverLimitError(
            OverLimit(member=name, size_bytes=size, max_bytes=MAX_MEMBER_BYTES)
        )
    return read_required_capsule_member(
        cdir / name, operation=_OPERATION, max_bytes=MAX_MEMBER_BYTES
    )


def _current(cdir: Path) -> tuple[dict[str, Any] | None, str | None, OverLimit | None]:
    """The capsule classified exactly as ``assess_capsule`` does, over bounded reads."""

    from novafabric.replay._replayability import entry_files_unread  # noqa: PLC0415
    from novafabric.replay._replayability_summary import assess_streams  # noqa: PLC0415

    try:
        manifest = load_capsule_manifest(cdir)
        if not isinstance(manifest, dict):
            return None, "capsule.yaml is not a mapping", None
        # A request learns nothing about host files from the capsule's claims.
        with entry_files_unread():
            summary = assess_streams(manifest, lambda name: _read_member(cdir, name))
    except _OverLimitError as over:
        info = over.info
        return (
            None,
            f"{info.member} is {info.size_bytes} bytes, over the {info.max_bytes}-byte bound "
            "this view classifies; nothing was classified. Run `nova replay --dry-run "
            "<capsule>` for the full answer.",
            info,
        )
    except Exception as exc:  # noqa: BLE001 -- reported to the user, never a 500
        return None, _error_text(exc, "the capsule for classification"), None
    return summary.as_dict(), None, None


RecordedState = Literal["present", "absent", "invalid"]


def _recorded(cdir: Path) -> tuple[dict[str, Any] | None, RecordedState, str | None]:
    from novafabric.replay._replayability_summary import (  # noqa: PLC0415
        REPLAYABILITY_REF,
        parse_replayability,
    )

    try:
        text = _read_member(cdir, REPLAYABILITY_REF)
        if text is None:
            return None, "absent", None
        return parse_replayability(text.encode("utf-8")), "present", None
    except _OverLimitError as over:
        return None, "invalid", f"{over.info.member} is over {over.info.max_bytes} bytes"
    except Exception as exc:  # noqa: BLE001 -- malformed or unusable member
        return None, "invalid", _error_text(exc, "the recorded replayability")


def mode_access(held_scope: Any) -> dict[str, ModeAccess]:
    """Per startable mode, its route's required scope against *held_scope* (a ``Scope``)."""
    from novafabric.serve.authz import required_scope, satisfies  # noqa: PLC0415

    out: dict[str, ModeAccess] = {}
    for mode, startable in DASHBOARD_STARTABLE_MODES.items():
        if not startable:
            continue
        required = required_scope("POST", f"/api/runs/{{run_id}}/replay/{MODE_ROUTE[mode]}")
        permitted = (
            required is not None and held_scope is not None and satisfies(held_scope, required)
        )
        out[mode] = ModeAccess(
            required_scope=None if required is None else required.value,
            held_scope=None if held_scope is None else held_scope.value,
            permitted=permitted,
        )
    return out


def _capsule_run_id(run_id: str, cdir: Path) -> str:
    """The run id replay results name (``replay_of_run_id`` is the manifest's ``run_id``)."""
    try:
        manifest = load_capsule_manifest(cdir)
    except Exception:  # noqa: BLE001 -- reported by ``current_error``; match the route id
        return run_id
    found = manifest.get("run_id") if isinstance(manifest, dict) else None
    return found if isinstance(found, str) and found else run_id


def replayability_view(
    run_id: str,
    cdir: Path,
    *,
    held_scope: Any = None,
    replay_roots: list[Path] | None = None,
    opens: Callable[[str], Path] | None = None,
) -> dict[str, Any]:
    """The response body for *run_id*, whose capsule is *cdir* (pure read).

    *replay_roots* are the directories searched for this run's replay results;
    by default ``$NOVAFABRIC_HOME/replays`` and the capsule's parent directory.
    *opens* is passed to :func:`recorded_replays`.
    """
    from novafabric.compliance.export._seal_guard import broken_seal  # noqa: PLC0415

    current, current_error, over_limit = _current(cdir)
    recorded, recorded_state, recorded_error = _recorded(cdir)
    seal = broken_seal(cdir)
    if seal.broken:
        current = _over_broken_seal(cdir, current)
        if recorded_state == "present":
            recorded, recorded_state = None, "invalid"
            recorded_error = "not shown: the capsule's seal does not verify"
    elif current is not None:
        current |= _serving_refusal(cdir)
    roots = replay_roots if replay_roots is not None else [replays_root(), cdir.parent]
    replays = recorded_replays(_capsule_run_id(run_id, cdir), roots, opens)
    body = ReplayabilityResponse(
        run_id=run_id,
        current=current,
        current_error=current_error,
        current_over_limit=over_limit,
        recorded=recorded,
        recorded_state=recorded_state,
        recorded_error=recorded_error,
        dashboard_modes=dict(DASHBOARD_STARTABLE_MODES),
        mode_access=mode_access(held_scope),
        recorded_replays=replays.listed,
        recorded_replays_not_listed=replays.not_listed,
        recorded_replays_dirs_not_scanned=replays.dirs_not_scanned,
        recorded_replays_error=replays.error,
        seal_status=seal.status,
        seal_reason=seal.reason,
    ).model_dump(mode="json")
    if seal.status is None:
        del body["seal_status"], body["seal_reason"]
    return body


def _over_broken_seal(cdir: Path, current: dict[str, Any] | None) -> dict[str, Any] | None:
    """*current* for a capsule whose seal does not verify: never read as replayable.

    ``strict_mocked`` and ``refusal`` change only where ``nova replay`` itself refuses.
    """
    if current is None:
        return None
    return {**current, "replayable": "none"} | _serving_refusal(cdir)


def _serving_refusal(cdir: Path) -> dict[str, Any]:
    """The fields that say ``nova replay --mode mocked`` refuses *cdir* for its seal, or none."""
    from novafabric.replay._capsule_seal import read_capsule_seal  # noqa: PLC0415
    from novafabric.replay._errors import CapsuleSealError  # noqa: PLC0415

    seal = read_capsule_seal(cdir, serving=True)
    if seal.state != "invalid":
        return {}
    refusal = CapsuleSealError(cdir.name, str(seal.reason))
    return {"strict_mocked": "refuse", "refusal": refusal.as_error()}


def _without_run_text(replay: dict[str, Any]) -> dict[str, Any]:
    """A listed replay below ``admin``: the run's own text is withheld, by the rule
    of the console read ``jobs.status`` for a replay report."""
    from novafabric.serve.console_read import without_run_text  # noqa: PLC0415

    held = {name: replay[name] for name in ("divergence_reason", "fidelity")}
    return {**replay, **without_run_text(held)}


def build_replay_workspace_router(
    verify_token: Callable[..., Any],
    *,
    capsule_dir: Path,
    resolve_capsule: Callable[[str, Path], Path],
    resolve_run_or_replay: Callable[[str, Path], Path] | None = None,
) -> APIRouter:
    """Router for ``GET /api/runs/{run_id}/replayability``.

    *resolve_run_or_replay* is the lookup of ``GET /api/diff``.

    *resolve_capsule* is injected so this module does not import ``serve.app``
    (which imports this one) -- the ``forensics`` / ``trust_surfaces`` pattern.
    """
    router = APIRouter(dependencies=[Depends(verify_token)], tags=["replay"])

    @router.get(
        "/api/runs/{run_id}/replayability",
        operation_id="dashboardGetReplayability",
        responses={200: {"model": ReplayabilityResponse}},
        response_model=None,
    )
    async def get_replayability(run_id: str, request: Request) -> dict[str, Any]:
        from novafabric.serve.authz import held_credential  # noqa: PLC0415
        from novafabric.serve.shown_paths import full_paths, shown_fields  # noqa: PLC0415

        cdir = await off_loop.in_thread(resolve_capsule, run_id, capsule_dir)
        held = held_credential(request)
        find = resolve_run_or_replay
        # The view parses the manifest, so it takes its turn with the other readers.
        async with off_loop.manifest_turn(request, cdir):
            view = await off_loop.in_thread(
                lambda: replayability_view(
                    run_id,
                    cdir,
                    held_scope=None if held is None else held.scope,
                    opens=None if find is None else lambda replay_id: find(replay_id, capsule_dir),
                )
            )
        full = full_paths(request)
        view["recorded_replays"] = [
            shown_fields(replay if full else _without_run_text(replay), "replay_dir", full=full)
            for replay in view["recorded_replays"]
        ]
        return view

    return router
