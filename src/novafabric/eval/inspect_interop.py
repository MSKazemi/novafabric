# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Inspect-AI eval-log interop — score-level bridge (NF-024, ADR-0108).

Imports the **scorer results** of an Inspect AI (UK AISI) JSON eval log as
evidence-grade :class:`~novafabric.eval.scores.Score` records, and exports a
capsule's ``scores.jsonl`` back as an Inspect-compatible JSON log. Parsing is
**pure stdlib JSON against the documented Inspect log structure** — interop
without installing ``inspect-ai`` (spec: ``the private design/spec/features/
NF-024-028-inspect-interop.md``).

Honesty invariants (ADR-0021 §4, spec R2–R4):

- **Versioned mapping.** The bridge supports the pinned Inspect JSON log
  ``version`` values in :data:`SUPPORTED_LOG_VERSIONS`; anything else errors
  naming the unsupported version. Every import is stamped with
  :data:`INSPECT_MAPPING_VERSION`.
- **Nothing dropped silently.** Inspect fields with no ``Score`` target are
  preserved in the result's ``unmapped`` block (``org.inspect.*`` namespace on
  disk). Content-bearing fields (prompts, model output, message transcripts,
  sample ``metadata``, and a score's ``answer`` / ``explanation`` / ``metadata`` /
  ``history``) are **enumerated by name** in ``omitted`` but deliberately not copied —
  full-content span import is the planned capsule-level bridge. This importer never
  copies prompt/response bytes, nor run configuration, errors or file contents (see
  ``_EVAL_FREE_TEXT_FIELDS`` and ``_SAMPLE_FREE_TEXT_FIELDS``), and every copied string is
  masked with the capsule secret scanner's rules; that says nothing about NovaFabric's own capture
  of model calls, which stores them by default (``docs/architecture.md``, invariant 4).
- **Foreign provenance is explicit.** Imported scores carry
  ``evaluator_id="inspect-ai:<scorer>"`` and a *synthetic* content-addressed
  ``eval_card_digest`` derived from the foreign scorer identity — it
  identifies the Inspect scorer + mapping version; it is **not** a signed
  NovaFabric eval card (NF-002).

Scope note (docs honesty): this is the **score-level** slice of NF-024. The
Solver-steps → span-tree import and byte-equal native round-trip from the spec
remain planned.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import math
import os
import stat
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from novafabric._capsule_fs import CapsuleEntryError, read_capsule_text
from novafabric._decode_error import without_document
from novafabric._json_depth import NestingTooDeepError, check_nesting
from novafabric._skipped_lines import count_skipped_lines
from novafabric.capture.secrets import (
    redact_identifiers,
    redact_json_strings,
    redact_secrets_in_text,
)
from novafabric.compliance.export._seal_guard import sealed_export
from novafabric.eval._inspect_run import CapturedRun, read_captured_run
from novafabric.eval.score_store import capsule_scores as scores_of_capsule
from novafabric.eval.scores import (
    INSPECT_EVALUATOR_PREFIX,
    Score,
    ScoreSource,
    ScoreValueType,
    effective_scores,
    imported_human_note,
)

#: Version of the Inspect ↔ NovaFabric score mapping implemented here (spec R2).
INSPECT_MAPPING_VERSION = "1.0.0"

#: Pinned Inspect JSON eval-log ``version`` values this bridge understands.
SUPPORTED_LOG_VERSIONS: tuple[int, ...] = (2,)

#: Reverse-DNS extension namespace for preserved Inspect-only data (spec R3).
INSPECT_EXTENSION_NS = "org.inspect"

#: Largest JSON log that is read; it is held in memory and parsed whole.
MAX_JSON_LOG_BYTES = 256 * 1024 * 1024
#: What one JSON document of a log may hold, counted before it is parsed (a list or object
#: two, a comma or colon one): a parsed value costs far more than its two or three bytes.
MAX_LOG_VALUES = 16_000_000

#: ``eval.metadata`` key of an exported log: what it leaves out or does not know.
EXPORT_NOTES_KEY = "dev.novafabric.export_notes"
_UNLISTED = "sample(s) are counted in the totals but not listed"
#: Marks an aggregate the export computed itself, so no import takes it for a source score.
_COMPUTED_KEY = "dev.novafabric.computed_by_export"

#: Capsule-relative path of the import record written by ``nova eval import-inspect``.
IMPORT_RECORD_PATH = Path("extensions") / INSPECT_EXTENSION_NS / "import.json"

#: Sample fields that may carry prompt/response content — enumerated, never copied
#: (ADR-0021 §4; the span-level bridge is the planned home for content import).
_CONTENT_FIELDS = (
    "input", "choices", "target", "messages", "output", "events", "store", "attachments",
    # Dataset-supplied per-sample data: as content-bearing as the input it describes.
    "metadata",
)

#: Score-record fields that carry content: the scorer's view of the model output
#: (``answer``), a judge's text (``explanation``), and free-form ``metadata`` /
#: ``history``. Enumerated by name in ``omitted``, never copied.
_SCORE_CONTENT_FIELDS = ("answer", "explanation", "metadata", "history")

#: ``eval`` header fields that hold run configuration an author wrote by hand: task and
#: solver arguments, system prompts, model arguments (API keys travel there), free
#: metadata. Named in ``omitted``, never copied, whatever their type.
_EVAL_FREE_TEXT_FIELDS = (
    "task_args", "task_args_passed", "solver_args", "model_args", "model_generate_config",
    "model_roles", "metadata", "task_attribs", "scorers", "metrics", "sandbox",
)

#: Structured ``eval`` header fields copied (into the redacted ``unmapped`` block). Any other
#: structured header value is named in ``omitted`` instead: an unknown block can hold text.
_EVAL_KEPT_STRUCTURED = ("revision", "packages", "config")

#: Sample fields that are free text or carry it (a traceback holds the prompt it died on, a
#: file map holds file contents, a setup script is code): named in ``omitted``, never copied.
_SAMPLE_FREE_TEXT_FIELDS = ("setup", "error", "error_retries", "files", "sandbox")

#: Structured sample fields copied: token and time accounting and the limit that fired.
_SAMPLE_KEPT_STRUCTURED = ("model_usage", "role_usage", "limit")

#: A categorical score value longer than this is text, not a verdict: no Score is made for it.
_MAX_CATEGORICAL_LEN = 64

#: Sample totals of one ``results.scores`` entry, given back by an export.
_SAMPLE_COUNTS = ("scored_samples", "unscored_samples")

#: Sample fields the score mapping consumes directly.
_MAPPED_SAMPLE_FIELDS = ("id", "epoch", "scores")

#: ``eval`` header fields consumed into :class:`InspectProvenance`.
_MAPPED_EVAL_FIELDS = ("run_id", "created", "task", "task_id", "model", "dataset")


class InspectLogError(ValueError):
    """The file is not a parseable/supported Inspect JSON eval log."""


class InspectProvenance(BaseModel):
    """Where an imported batch of scores came from (spec R2/R4)."""

    model_config = ConfigDict(extra="forbid")

    source: Literal["inspect-ai"] = "inspect-ai"
    mapping_version: str = INSPECT_MAPPING_VERSION
    log_version: int
    task: str = ""
    task_id: str = ""
    inspect_run_id: str = ""
    model: str = ""
    dataset_name: str = ""
    created: str = ""


class InspectImportResult(BaseModel):
    """Everything an Inspect log import produced — scores plus honesty ledger."""

    model_config = ConfigDict(extra="forbid")

    provenance: InspectProvenance
    scores: list[Score] = Field(default_factory=list)
    #: Inspect fields with no Score target, preserved verbatim (spec R3).
    unmapped: dict[str, Any] = Field(default_factory=dict)
    #: Content-bearing fields enumerated by name but not copied (ADR-0021 §4).
    omitted: list[str] = Field(default_factory=list)
    #: ``{subject, id, epoch}`` of each sample: a score holds only the digest of them.
    samples: list[dict[str, Any]] = Field(default_factory=list)
    #: The source entry of each aggregate score, so an export can give it back.
    aggregates: list[dict[str, Any]] = Field(default_factory=list)


def _digest(obj: Any) -> str:
    """``sha256:<hex>`` over the canonical JSON of *obj* (content-addressed)."""
    canonical = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _sample_identity(subject: str, sample: dict[str, Any]) -> dict[str, Any] | None:
    """The import-record entry that gives *subject* its id and epoch back on export."""
    sample_id, epoch = sample.get("id"), sample.get("epoch", 1)
    if any(isinstance(v, bool) for v in (sample_id, epoch)) or not isinstance(epoch, int):
        return None
    if not isinstance(sample_id, (int, str)):
        return None
    masked = redact_identifiers(str(sample_id))
    if masked != str(sample_id):
        sample_id = f"{masked}~{subject[7:15]}"  # two masked ids stay distinct
    return {"subject": subject, "id": sample_id, "epoch": epoch}


def _entry_qualifiers(entry: dict[str, Any], scorer: str) -> list[str]:
    """What tells *entry* from another ``results.scores`` entry of the same scorer.

    A dict-valued scorer writes one entry per key (``name``), and epoch reducers one per
    reducer. A name ``<scorer>/<metric>`` over that one metric is how our own export
    writes a capsule score, and says nothing the score name does not.
    """
    name, reducer, metrics = (entry.get(k) for k in ("name", "reducer", "metrics"))
    own_form = isinstance(metrics, dict) and [f"{scorer}/{m}" for m in metrics] == [name]
    found: list[str] = []
    if isinstance(name, str) and name and name != scorer and not own_form:
        found.append(name)
    if isinstance(reducer, str) and reducer:
        found.append(reducer)
    return found


def _scorer_card_digest(scorer: str) -> str:
    """Synthetic content-addressed identity for a foreign Inspect scorer."""
    return _digest(
        {"source": "inspect-ai", "scorer": scorer, "mapping_version": INSPECT_MAPPING_VERSION}
    )


def _scorer_source(scorer: str) -> ScoreSource:
    """Inspect scorer kind → ``Score.source`` (spec R1: ``judge|code``).

    Inspect's model-graded scorers follow the documented ``model_graded_*``
    naming convention; everything else is deterministic scorer code.
    """
    return ScoreSource.JUDGE if scorer.startswith("model_graded") else ScoreSource.CODE


def _json_safe(value: Any) -> Any:
    """NaN and infinity are not JSON: keep them as strings."""
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if isinstance(value, dict):
        return {k: _json_safe(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_json_safe(v) for v in value]
    return value


def _keep_or_omit(
    key: str, value: Any, unmapped: dict[str, Any], omitted: list[str]
) -> None:
    """Preserve a scalar; list a structured value by name (it can hold prompts)."""
    if isinstance(value, (str, int, float)):
        unmapped[key] = value
    elif value is not None:
        omitted.append(key)


def _text(value: Any) -> str:
    """A header value as a string with every secret-rule match masked."""
    return redact_secrets_in_text(str(value or ""))


def _preserve(
    name: str,
    value: Any,
    unmapped: dict[str, Any],
    omitted: list[str],
    *,
    free_text: tuple[str, ...],
    kept_structured: tuple[str, ...],
    key: str,
) -> None:
    """Copy a scalar, or a structured value on the allow-list; name everything else."""
    if value is None:
        unmapped[name] = None
    elif key in free_text:
        omitted.append(name)
    elif isinstance(value, (dict, list)) and key not in kept_structured:
        omitted.append(name)
    else:
        unmapped[name] = value


def _map_value(value: Any) -> tuple[bool | float | str, ScoreValueType] | None:
    """Map an Inspect score value to ``(value, value_type)``; ``None`` = unmappable.

    Inspect's ``"C"``/``"I"``/``"P"``/``"N"`` verdict strings stay categorical —
    no lossy coercion. Structured (dict/list) values have no Score target and go
    to the ``unmapped`` block instead.
    """
    if isinstance(value, bool):
        return value, ScoreValueType.BOOLEAN
    if isinstance(value, (int, float)):
        try:
            number = float(value)
        except OverflowError:
            return None
        return (number, ScoreValueType.NUMERIC) if math.isfinite(number) else None
    if isinstance(value, str):
        return value, ScoreValueType.CATEGORICAL
    return None


def import_inspect_log(path: str | Path) -> InspectImportResult:
    """Import an Inspect AI JSON eval log's scores as NovaFabric ``Score`` records.

    Raises :class:`FileNotFoundError` when *path* does not exist and
    :class:`InspectLogError` when it is not a regular file of at most
    ``MAX_JSON_LOG_BYTES`` holding a parseable, boundedly nested Inspect JSON
    log at a supported (pinned) log version.
    """
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"Inspect log not found: {p}")
    try:
        raw = read_log_bytes(p, MAX_JSON_LOG_BYTES)
        count_log_values(raw, str(p))
        data = json.loads(raw.decode("utf-8"))
        del raw
        check_nesting(data)
    except NestingTooDeepError as exc:
        raise InspectLogError(f"{p}: {exc}") from exc
    except (ValueError, RecursionError) as exc:
        raise InspectLogError(f"{p}: not valid JSON: {exc}") from without_document(exc)
    return import_inspect_data(data, str(p))


def count_log_values(data: bytes, name: str) -> int:
    """The values *data* would parse into; :class:`InspectLogError` over the limit."""
    from novafabric.diff._shape import TooManyValuesError, scan_json_line  # noqa: PLC0415

    try:
        # The depth is judged on the parsed value.
        return scan_json_line(data, MAX_LOG_VALUES, sys.maxsize)
    except TooManyValuesError:
        raise InspectLogError(f"{name}: holds more than {MAX_LOG_VALUES} JSON values") from None


def read_log_bytes(path: Path, limit: int) -> bytes:
    """Read an untrusted log: a regular file of at most *limit* bytes."""
    if not path.is_file():  # before open: a directory or device is not a log
        raise InspectLogError(f"{path} is not a regular file")
    # Non-blocking and re-checked: the path can be swapped for a FIFO meanwhile.
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
    with os.fdopen(fd, "rb") as handle:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise InspectLogError(f"{path} is not a regular file")
        data = handle.read(limit + 1)
    if len(data) > limit:
        raise InspectLogError(f"{path} is larger than {limit} bytes")
    return data


def import_inspect_data(data: Any, label: str) -> InspectImportResult:
    """:func:`import_inspect_log` over an already-parsed log; *label* names it in errors."""
    if not isinstance(data, dict):
        raise InspectLogError(f"{label}: expected a JSON object at the top level")

    version = data.get("version")
    if not isinstance(version, int):
        raise InspectLogError(f"{label}: missing integer 'version' — not an Inspect eval log")
    if version not in SUPPORTED_LOG_VERSIONS:
        raise InspectLogError(
            f"{label}: unsupported Inspect log version {version} "
            f"(supported: {', '.join(str(v) for v in SUPPORTED_LOG_VERSIONS)})"
        )

    eval_block = data.get("eval")
    if not isinstance(eval_block, dict):
        raise InspectLogError(f"{label}: missing 'eval' header block — not an Inspect eval log")
    samples = data.get("samples", [])
    if not isinstance(samples, list):
        raise InspectLogError(f"{label}: 'samples' must be a list")

    dataset = eval_block.get("dataset")
    dataset_name = dataset.get("name", "") if isinstance(dataset, dict) else ""
    provenance = InspectProvenance(
        log_version=version,
        task=_text(eval_block.get("task")),
        task_id=_text(eval_block.get("task_id")),
        inspect_run_id=_text(eval_block.get("run_id")),
        model=_text(eval_block.get("model")),
        dataset_name=_text(dataset_name),
        created=_text(eval_block.get("created")),
    )

    unmapped: dict[str, Any] = {}
    omitted: list[str] = []
    scores: list[Score] = []
    identities: list[dict[str, Any]] = []
    aggregates: list[dict[str, Any]] = []
    names: dict[str, str] = {}

    def score_name(value: Any) -> str:
        """Masked scorer or metric name; two raw names never share one."""
        raw = str(value or "")
        if raw not in names:
            masked = redact_secrets_in_text(raw)
            name, n = masked, 2
            while name in names.values():
                name, n = f"{masked}~{n}", n + 1
            names[raw] = name
        return names[raw]

    # Top-level status, error, plan, ...: never dropped silently.
    for key, value in data.items():
        if key not in ("version", "eval", "samples", "results"):
            _keep_or_omit(key, value, unmapped, omitted)

    # eval-header fields with no native target: preserved (spec R3).
    for key, value in eval_block.items():
        if key not in _MAPPED_EVAL_FIELDS:
            _preserve(
                f"eval.{key}", value, unmapped, omitted,
                free_text=_EVAL_FREE_TEXT_FIELDS, kept_structured=_EVAL_KEPT_STRUCTURED, key=key,
            )

    # Per-sample scorer results → span-subject Scores.
    for idx, sample in enumerate(samples):
        if not isinstance(sample, dict):
            unmapped[f"samples[{idx}]"] = sample
            continue
        sample_id = sample.get("id", idx)
        epoch = sample.get("epoch", 1)
        subject = _digest({"task": provenance.task, "sample_id": sample_id, "epoch": epoch})
        identity = _sample_identity(subject, sample)
        if identity is not None:
            identities.append(identity)
        sample_scores = sample.get("scores")
        if sample_scores is not None and not isinstance(sample_scores, dict):
            # Not the shape Inspect writes; it may hold anything, so name it only.
            omitted.append(f"samples[{idx}].scores")
        if isinstance(sample_scores, dict):
            for raw_scorer, record in sample_scores.items():
                scorer = score_name(raw_scorer)
                loc = f"samples[{idx}].scores.{scorer}"
                if not scorer or not isinstance(record, dict):
                    unmapped[loc] = record
                    continue
                mapped = _map_value(record.get("value"))
                if mapped is None:
                    # A structured/absent value has no Score target — preserved,
                    # never silently dropped.
                    unmapped[f"{loc}.value"] = record.get("value")
                elif (
                    mapped[1] is ScoreValueType.CATEGORICAL
                    and len(str(mapped[0])) > _MAX_CATEGORICAL_LEN
                ):
                    # Long text is model output or a judge's prose, not a verdict.
                    omitted.append(f"{loc}.value")
                else:
                    value, value_type = mapped
                    if isinstance(value, str):
                        value = redact_secrets_in_text(value)
                    scores.append(
                        Score(
                            subject=subject,
                            subject_kind="span",
                            name=scorer,
                            value=value,
                            value_type=value_type,
                            source=_scorer_source(scorer),
                            evaluator_id=f"{INSPECT_EVALUATOR_PREFIX}{scorer}",
                            eval_card_digest=_scorer_card_digest(scorer),
                        )
                    )
                for k, v in record.items():
                    if k in _SCORE_CONTENT_FIELDS and v is not None:
                        omitted.append(f"{loc}.{k}")
                extras = {
                    k: v
                    for k, v in record.items()
                    if k != "value" and k not in _SCORE_CONTENT_FIELDS and v is not None
                }
                if extras:
                    unmapped[loc] = extras
        # Content-bearing fields: enumerated by name, not copied (ADR-0021 §4).
        for field in _CONTENT_FIELDS:
            if field in sample:
                omitted.append(f"samples[{idx}].{field}")
        for key, value in sample.items():
            if key not in _MAPPED_SAMPLE_FIELDS and key not in _CONTENT_FIELDS:
                _preserve(
                    f"samples[{idx}].{key}", value, unmapped, omitted,
                    free_text=_SAMPLE_FREE_TEXT_FIELDS,
                    kept_structured=_SAMPLE_KEPT_STRUCTURED, key=key,
                )
        if sample.get("error"):
            unmapped[f"samples[{idx}].errored"] = True

    # Aggregate results → capsule-subject Scores (one per scorer metric).
    results = data.get("results")
    if isinstance(results, dict):
        for key, value in results.items():
            if key != "scores":
                _keep_or_omit(f"results.{key}", value, unmapped, omitted)
        agg_subject = _digest(
            {"task": provenance.task, "task_id": provenance.task_id, "scope": "results"}
        )
        aggregate_entries = results.get("scores", []) or []
        # A scorer with several entries needs more than its name to tell them apart.
        per_scorer = Counter(
            str(e.get("scorer") or e.get("name") or "")
            for e in aggregate_entries
            if isinstance(e, dict) and not _is_computed(e)
        )
        taken: set[str] = set()
        for entry_idx, entry in enumerate(aggregate_entries):
            if not isinstance(entry, dict):
                unmapped[f"results.scores[{entry_idx}]"] = entry
                continue
            if _is_computed(entry):
                # Our own export's average over the sample scores, which are imported.
                omitted.append(f"results.scores[{entry_idx}]")
                continue
            raw_scorer = entry.get("scorer") or entry.get("name")
            scorer = score_name(raw_scorer)
            if not scorer:
                unmapped[f"results.scores[{entry_idx}]"] = entry
                continue
            name, reducer = entry.get("name"), entry.get("reducer")
            name = score_name(name) if isinstance(name, str) and name else scorer
            reducer = score_name(reducer) if isinstance(reducer, str) and reducer else None
            label = scorer
            if per_scorer[str(raw_scorer)] > 1:
                parts = [score_name(p) for p in _entry_qualifiers(entry, str(raw_scorer))]
                if parts:
                    label = f"{scorer}[{','.join(parts)}]"
            for key, value in entry.items():
                if key in ("name", "scorer", "metrics") or value is None or value in ({}, []):
                    continue
                if key == "reducer" and isinstance(value, str):
                    continue
                # Scorer arguments and free metadata are hand-written text: named only.
                if key in ("params", "metadata"):
                    omitted.append(f"results.scores[{entry_idx}].{key}")
                else:
                    _keep_or_omit(f"results.scores[{entry_idx}].{key}", value, unmapped, omitted)
            metrics = entry.get("metrics")
            if not isinstance(metrics, dict):
                if metrics is not None:
                    unmapped[f"results.scores[{entry_idx}].metrics"] = metrics
                continue
            for raw_metric_name, metric in metrics.items():
                metric_name = score_name(raw_metric_name)
                metric_value = metric.get("value") if isinstance(metric, dict) else metric
                mapped = _map_value(metric_value)
                if mapped is None or mapped[1] is not ScoreValueType.NUMERIC:
                    unmapped[f"results.scores.{label}.metrics.{metric_name}"] = metric
                    continue
                full_name, n = f"{label}/{metric_name}", 2
                while full_name in taken:  # two entries that nothing else tells apart
                    full_name, n = f"{label}~{n}/{metric_name}", n + 1
                taken.add(full_name)
                aggregates.append(
                    {
                        "score": full_name,
                        "entry": entry_idx,
                        "name": name,
                        "scorer": scorer,
                        "reducer": reducer,
                        "metric": metric_name,
                        **{
                            key: entry[key]
                            for key in _SAMPLE_COUNTS
                            if type(entry.get(key)) is int
                        },
                    }
                )
                scores.append(
                    Score(
                        subject=agg_subject,
                        subject_kind="capsule",
                        name=full_name,
                        value=mapped[0],
                        value_type=ScoreValueType.NUMERIC,
                        source=_scorer_source(scorer),
                        evaluator_id=f"{INSPECT_EVALUATOR_PREFIX}{scorer}",
                        eval_card_digest=_scorer_card_digest(scorer),
                    )
                )

    # Whatever was copied is masked by the capsule scanner's own rule pack, escape-aware.
    return InspectImportResult(
        provenance=provenance,
        scores=scores,
        unmapped=_json_safe(redact_json_strings(unmapped)),
        omitted=redact_json_strings(omitted),
        samples=identities,
        aggregates=aggregates,
    )


def _read_import_record(capsule_dir: Path) -> dict[str, Any]:
    """The ``org.inspect`` import record, if this capsule was imported (else {})."""
    record_path = capsule_dir / IMPORT_RECORD_PATH
    if not record_path.is_file():
        return _read_eval_ledger(capsule_dir)
    try:
        loaded = json.loads(
            read_capsule_text(
                capsule_dir, IMPORT_RECORD_PATH.as_posix(), operation="reading an import record"
            )
        )
    except (json.JSONDecodeError, UnicodeDecodeError, CapsuleEntryError):
        return {}
    return loaded if isinstance(loaded, dict) else {}


def _read_eval_ledger(capsule_dir: Path) -> dict[str, Any]:
    """The ``.eval`` import ledger in the shape of the JSON import record ({} if none).

    Raises:
        InspectLogError: the ledger is there and cannot be read; an export without it
            would state a status, model and task it does not know.
    """
    from novafabric.eval.inspect_eval_log import _load_ledger  # noqa: PLC0415

    ledger = _load_ledger(capsule_dir)
    if not ledger:
        return {}
    results = ledger.get("results")
    totals = results.items() if isinstance(results, dict) else ()
    return {
        "provenance": ledger.get("provenance"),
        "samples": ledger.get("samples"),
        "aggregates": ledger.get("aggregates"),
        "unmapped": {
            "status": ledger.get("status"),
            **{f"results.{key}": value for key, value in totals},
        },
    }


def _export_notes(
    run: CapturedRun | None,
    prov: dict[str, Any],
    *,
    status_known: bool,
    scored: bool,
    computed: bool,
    numbered: int,
    unlisted: int,
    imported: list[Score],
) -> list[str]:
    """What the exported log leaves out or states without knowing, one line each."""
    notes = [
        "sample inputs, targets, messages, events and model outputs are not in the "
        "export; input and target are empty"
    ]
    if scored:
        notes.append("scorer answers and explanations are not in the export")
    humans = sum(s.source is ScoreSource.HUMAN for s in imported)
    if humans:
        notes.append(imported_human_note(humans))
    elif imported:
        notes.append(
            f"{len(imported)} score(s) were imported from another tool; their source is "
            "that tool's word"
        )
    if computed:
        notes.append(
            "the aggregate metrics over sample scores are computed by NovaFabric, not "
            "taken from the source"
        )
    if run is None:
        notes.append("token usage and the run's start and end times are not in the export")
    else:
        if run.error:
            notes.append("the error text is not copied; only the error type and exit code are")
        if run.lost_calls_unknown:
            notes.append(
                "how many model calls capture lost is unknown, so no token usage is written"
            )
        elif run.unknown_usage:
            notes.append(
                f"token usage is unknown for {', '.join(sorted(run.unknown_usage))}: "
                "it is left out, not written as 0"
            )
    if unlisted > 0:
        notes.append(f"{unlisted} {_UNLISTED}")
    if not (run.model if run else prov.get("model")):
        notes.append("the model name is unknown: novafabric/unknown is a placeholder")
    if not prov.get("task"):
        notes.append(
            "no evaluation task name is recorded: novafabric/capsule is a placeholder"
        )
    if not (run.created_at if run else prov.get("created")):
        notes.append(
            "the creation time is unknown: the export time is written, because Inspect "
            "requires one"
        )
    if not status_known:
        notes.append("the run status is unknown: it is written as started")
    if numbered:
        notes.append(f"no sample id is recorded for {numbered} sample(s): they are numbered")
    return notes


def _source_identities(kept: object) -> dict[str, tuple[int | str, int]]:
    """``subject -> (id, epoch)`` from the import record; malformed entries are ignored."""
    found: dict[str, tuple[int | str, int]] = {}
    for entry in kept if isinstance(kept, list) else []:
        if not isinstance(entry, dict):
            continue
        subject, sample_id, epoch = (entry.get(k) for k in ("subject", "id", "epoch"))
        if (
            isinstance(subject, str)
            and isinstance(sample_id, (int, str))
            and isinstance(epoch, int)
        ):
            found[subject] = (sample_id, epoch)
    return found


def _is_computed(entry: dict[str, Any]) -> bool:
    """True for an aggregate our own export computed over the sample scores."""
    marks = entry.get("metadata")
    return isinstance(marks, dict) and marks.get(_COMPUTED_KEY) is True


def _source_entries(kept: object) -> dict[str, dict[str, Any]]:
    """``score name -> source entry`` from the import record; malformed rows are ignored."""
    found: dict[str, dict[str, Any]] = {}
    for row in kept if isinstance(kept, list) else []:
        if not isinstance(row, dict) or type(row.get("entry")) is not int:
            continue
        if all(isinstance(row.get(k), str) for k in ("score", "name", "scorer", "metric")):
            found[row["score"]] = row
    return found


def _results_entries(capsule_scores: list[Score], kept: object) -> list[dict[str, Any]]:
    """The capsule-level scores as ``results.scores`` entries.

    A score the import record knows goes back under its source entry's name, scorer and
    reducer, one entry holding all its metrics. Any other is an entry of its own, named
    by the score.
    """
    sources = _source_entries(kept)
    rebuilt: dict[int, dict[str, Any]] = {}
    entries: list[dict[str, Any]] = []
    for s in capsule_scores:
        imported = s.evaluator_id.startswith(INSPECT_EVALUATOR_PREFIX)
        source = sources.get(s.name) if imported else None
        scorer, _, metric = s.name.partition("/")
        name, scorer = s.name, scorer or s.name
        if source:
            name, scorer, metric = source["name"], source["scorer"], source["metric"]
        entry: dict[str, Any] = {"name": name, "scorer": scorer, "metrics": {}, "params": {}}
        if source:
            if isinstance(source.get("reducer"), str):
                entry["reducer"] = source["reducer"]
            entry.update({k: source[k] for k in _SAMPLE_COUNTS if type(source.get(k)) is int})
        if source is None:
            entry["metadata"] = _origin_marks(s)
        if isinstance(s.value, str):
            # Inspect metrics are numeric; a categorical score is not one.
            entry["metadata"] = {**entry.get("metadata", {}), "dev.novafabric.value": s.value}
            entries.append(entry)
            continue
        metric = metric or "value"
        if source:
            earlier = rebuilt.get(source["entry"])
            if earlier is not None and metric not in earlier["metrics"]:
                entry = earlier
            else:
                rebuilt[source["entry"]] = entry
                entries.append(entry)
        else:
            entries.append(entry)
        entry["metrics"][metric] = {"name": metric, "value": s.value}
    return entries


def _source_total(kept: object, key: str) -> int | None:
    """A sample total the imported log stated, if the import record holds one."""
    value = kept.get(f"results.{key}") if isinstance(kept, dict) else None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _captured_run(capsule_dir: Path) -> CapturedRun | None:
    """The capsule's own run, unless it holds an imported log: then the log is exported."""
    record = capsule_dir / IMPORT_RECORD_PATH
    if any(os.path.lexists(p) for p in (record, record.with_name("eval-import.json"))):
        return None
    return read_captured_run(capsule_dir)


def _origin_marks(score: Score) -> dict[str, Any]:
    """Who a score says it is from, and that it came from another tool if it did."""
    marks: dict[str, Any] = {"dev.novafabric.source": score.source.value}
    if score.imported:
        # ``source`` is then that tool's word: "human" is not shown to be a person.
        marks["dev.novafabric.imported"] = True
    return marks


def _sample_scores(scores: list[Score]) -> dict[str, Any]:
    """Inspect scores by name; two scores of one name are both kept (``name~2``)."""
    found: dict[str, Any] = {}
    for s in scores:
        name, n = s.name, 2
        while name in found:
            name, n = f"{s.name}~{n}", n + 1
        found[name] = {
            "value": s.value,
            "answer": None,
            "explanation": None,
            "metadata": {
                "dev.novafabric.score_id": s.score_id,
                "dev.novafabric.subject": s.subject,
                **_origin_marks(s),
                "dev.novafabric.eval_card_digest": s.eval_card_digest,
            },
        }
    return found


def _run_sample(run: CapturedRun, scores: list[Score]) -> dict[str, Any]:
    """The captured run as one Inspect sample, holding its run-level scores."""
    sample: dict[str, Any] = {
        "id": run.run_id,
        "epoch": 1,
        "input": "",
        "target": "",
        "scores": _sample_scores(scores),
        "metadata": {"dev.novafabric.run_status": run.run_status},
        "model_usage": run.usage,
        "started_at": run.created_at or None,
        "completed_at": run.finished_at or None,
        "total_time": run.duration_s,
    }
    if run.unknown_usage:
        sample["metadata"]["dev.novafabric.unknown_usage"] = run.unknown_usage
    if run.lost_calls_unknown:
        sample["metadata"]["dev.novafabric.lost_model_calls"] = "unknown"
    if run.error:
        sample["error"] = run.error
    return sample


@sealed_export("capsule")
def export_inspect_log(
    capsule: str | Path, *, skipped: dict[str, int] | None = None
) -> dict[str, Any]:
    """Export a capsule's ``scores.jsonl`` as an Inspect-compatible JSON log dict.

    A capsule with no score log and no run of its own exports a valid, honest,
    empty log (additive-first). When the capsule was itself imported from Inspect, the preserved
    ``org.inspect`` header (task/model/run id) is restored so the Inspect-native
    header portion round-trips. So are the ids and epochs of its samples; a sample the
    record does not name is numbered. So are its sample totals: a sample that errored
    before it was scored has no score here, and counting only scored samples would
    make an incomplete run read as a complete one.

    A capsule NovaFabric captured itself is exported as one sample for the run, with
    its outcome, model and token usage, before any sample for a scored span. Usage
    that was not recorded is left out and named in the metadata, never written as 0.
    *skipped*, when given, receives per file how many of its lines could not be read.
    """
    capsule_dir = Path(capsule)
    if not capsule_dir.is_dir():
        raise FileNotFoundError(f"not a capsule directory: {capsule_dir}")
    # A correction replaces the score it supersedes (ADR-0119), here as in nova query.
    scores = effective_scores(scores_of_capsule(capsule_dir))

    record = _read_import_record(capsule_dir)
    prov = record.get("provenance", {}) if isinstance(record.get("provenance"), dict) else {}

    kept = record.get("unmapped")
    status = kept.get("status") if isinstance(kept, dict) else None

    span_scores = [s for s in scores if s.subject_kind == "span"]
    capsule_scores = [s for s in scores if s.subject_kind == "capsule"]

    # One Inspect sample per distinct span subject, in first-seen order.
    subjects: list[str] = []
    for s in span_scores:
        if s.subject not in subjects:
            subjects.append(s.subject)

    identities = _source_identities(record.get("samples"))
    taken = {str(sample_id) for sample_id, _ in identities.values()}
    numbers = (n for n in itertools.count(1) if str(n) not in taken)

    run = _captured_run(capsule_dir)
    if run and skipped is not None:
        skipped.update(count_skipped_lines(capsule_dir, "model-calls.jsonl"))
    samples: list[dict[str, Any]] = [_run_sample(run, capsule_scores)] if run else []
    numbered = sum(1 for subject in subjects if subject not in identities)
    for subject in subjects:
        sample_id, epoch = identities.get(subject) or (next(numbers), 1)
        samples.append(
            {
                "id": sample_id,
                "epoch": epoch,
                "input": "",
                "target": "",
                "scores": _sample_scores([s for s in span_scores if s.subject == subject]),
            }
        )

    # Capsule-level scores (e.g. re-exported Inspect aggregates) pass through, first:
    # Inspect's viewer shows the first metric as the run's score.
    results_scores = _results_entries(capsule_scores, record.get("aggregates"))
    # Aggregate metrics: booleans → accuracy (pass rate), numerics → mean.
    taken_entries = {entry["name"] for entry in results_scores}
    names: list[str] = []
    for s in span_scores:
        if s.name not in names:
            names.append(s.name)
    for name in names:
        group = [s for s in span_scores if s.name == name]
        metrics: dict[str, Any] = {}
        booleans = [s for s in group if s.value_type is ScoreValueType.BOOLEAN]
        numerics = [s for s in group if s.value_type is ScoreValueType.NUMERIC]
        if booleans:
            rate = sum(1 for s in booleans if s.value) / len(booleans)
            metrics["accuracy"] = {"name": "accuracy", "value": rate}
        if numerics:
            mean = sum(float(s.value) for s in numerics) / len(numerics)
            metrics["mean"] = {"name": "mean", "value": mean}
        metrics["count"] = {"name": "count", "value": len(group)}
        results_scores.append(
            {
                # An entry given back from the source keeps the name; ours takes another.
                "name": f"{name}~computed" if name in taken_entries else name,
                "scorer": name,
                "metrics": metrics,
                "params": {},
                "metadata": {_COMPUTED_KEY: True},
            }
        )

    total = _source_total(kept, "total_samples")
    completed = _source_total(kept, "completed_samples")
    finished = sum(1 for sample in samples if "error" not in sample)
    total_samples = len(samples) if total is None else max(total, len(samples))
    metadata = {
        EXPORT_NOTES_KEY: _export_notes(
            run,
            prov,
            status_known=run is not None or isinstance(status, str),
            scored=bool(scores),
            computed=bool(span_scores),
            numbered=numbered,
            unlisted=total_samples - len(samples),
            imported=[s for s in scores if s.external_ref is not None],
        ),
        "dev.novafabric.exporter": "novafabric",
        "dev.novafabric.mapping_version": INSPECT_MAPPING_VERSION,
        "dev.novafabric.token_usage": run.usage_state if run else "not-exported",
    }

    return {
        # Pinned: what a capsule states about its source does not choose the format.
        "version": SUPPORTED_LOG_VERSIONS[-1],
        "status": (
            run.inspect_status if run else status if isinstance(status, str) else "started"
        ),
        "eval": {
            "run_id": run.run_id if run else prov.get("inspect_run_id", ""),
            # Inspect refuses a log without a creation time.
            "created": (run.created_at if run else prov.get("created"))
            or datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "task": prov.get("task", "novafabric/capsule"),
            "task_id": prov.get("task_id", ""),
            "model": (run.model if run else prov.get("model")) or "novafabric/unknown",
            "dataset": {"name": prov.get("dataset_name", ""), "samples": len(samples)},
            "packages": {},
            "config": {},
            "metadata": metadata,
        },
        "plan": {"name": "plan", "steps": []},
        "results": {
            # Scores added after the import can name samples the source did not have.
            "total_samples": total_samples,
            "completed_samples": finished if completed is None else completed,
            "scores": results_scores,
        },
        "stats": {
            "started_at": run.created_at if run else "",
            "completed_at": run.finished_at if run else "",
            "model_usage": run.usage if run else {},
        },
        "error": run.error if run and run.inspect_status == "error" else None,
        "samples": samples,
    }
