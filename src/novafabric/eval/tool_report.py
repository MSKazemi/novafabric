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

"""Test-run capsules from promptfoo and garak result files (experimental).

This module **reads a result file the tool already wrote**. It never runs the
tool, imports it, calls a model or opens a socket. Parsing is stdlib JSON.

What a capsule written here does and does not show:

- NovaFabric computes the report file's SHA-256, a digest of the configuration
  the report contains, and the per-case counts, and it refuses a report whose
  own totals do not match its rows.
- Everything about the test itself (that it ran, against which target, with
  which tool version, and each verdict) is **the tool's claim**, copied.
- A seal, when NovaSeal is configured, shows the capsule was not changed after
  the import. It says nothing about the report before the import.

No prompt, output, attack string, variable, grader reason or error text is
copied into the capsule.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Literal, NoReturn

from pydantic import BaseModel, ConfigDict, Field

from novafabric._decode_error import without_document
from novafabric.capture.finalize import FinalizeResult

TOOL_REPORT_FORMAT = "1"
EXTENSION_NS = "io.novafabric.test_run"
#: Capsule-relative path of the record. Sealed through ``evidence_digests``.
REPORT_REF = f"extensions/{EXTENSION_NS}/report.json"

#: Bounds: a larger report is refused, never truncated.
MAX_REPORT_BYTES = 256 * 1024 * 1024
MAX_CASES = 200_000
_MAX_LABEL = 256

Outcome = Literal["passed", "failed", "error", "unscored", "incomplete"]
ToolName = Literal["promptfoo", "garak"]

_NOT_VERIFIED = (
    "that the tool ran, or ran the way the report says",
    "which model or system was actually tested",
    "that the report was not edited before NovaFabric read it",
    "that any verdict or score is correct",
)
_CLAIMED = ("tool name and version", "case identifiers", "verdicts", "scores", "timestamps")
_COMPUTED = (
    "report SHA-256 and size",
    "configuration digest (over the configuration written in the report)",
    "case counts, checked against the tool's own totals",
)


class ToolReportError(ValueError):
    """The file is not a complete, consistent, supported tool report."""


class CaseResult(BaseModel):
    """One test case. Identifiers, verdict and numbers only."""

    model_config = ConfigDict(extra="forbid")

    case_id: str
    outcome: Outcome
    #: promptfoo provider id, or garak probe name.
    subject: str | None = None
    #: promptfoo: ``{"score": x}``. garak: one list per detector, ``None`` = unscored.
    scores: dict[str, float | list[float | None]] = Field(default_factory=dict)


class Verification(BaseModel):
    """What NovaFabric computed, what the tool claims, and what nobody checked."""

    model_config = ConfigDict(extra="forbid")

    computed_by_novafabric: list[str] = Field(default_factory=lambda: list(_COMPUTED))
    claimed_by_tool: list[str] = Field(default_factory=lambda: list(_CLAIMED))
    not_verified: list[str] = Field(default_factory=lambda: list(_NOT_VERIFIED))


class ToolRunReport(BaseModel):
    """The record written to :data:`REPORT_REF`."""

    model_config = ConfigDict(extra="forbid")

    format: str = TOOL_REPORT_FORMAT
    tool: ToolName
    #: ``None`` when the report does not name one.
    tool_version: str | None = None
    tool_run_id: str | None = None
    started_at: str | None = None
    finished_at: str | None = None
    targets: list[str] = Field(default_factory=list)
    config_digest: str
    source_sha256: str
    source_size_bytes: int
    cases: list[CaseResult]
    #: Number of cases per outcome. Every outcome is listed, zero included.
    counts: dict[str, int]
    verification: Verification = Field(default_factory=Verification)


# ── parsing helpers ──────────────────────────────────────────────────────────


def _reject_constant(name: str) -> NoReturn:
    raise ToolReportError(f"non-finite number {name!r} in report")


def _loads(text: str, where: str) -> Any:
    try:
        return json.loads(text, parse_constant=_reject_constant)
    except (json.JSONDecodeError, RecursionError) as exc:
        raise ToolReportError(f"{where}: not valid JSON") from exc


def _read(path: str | Path) -> tuple[bytes, str]:
    p = Path(path)
    if not p.is_file():
        raise ToolReportError(f"report is not a regular file: {p}")
    with p.open("rb") as handle:
        data = handle.read(MAX_REPORT_BYTES + 1)
    if len(data) > MAX_REPORT_BYTES:
        raise ToolReportError(f"report is larger than {MAX_REPORT_BYTES} bytes")
    try:
        return data, data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ToolReportError("report is not UTF-8") from without_document(exc)


def _sha256(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _config_digest(config: dict[str, Any]) -> str:
    canonical = json.dumps(config, sort_keys=True, separators=(",", ":"))
    # ``surrogatepass``: a lone surrogate escape is valid JSON and must not crash.
    return _sha256(canonical.encode("utf-8", errors="surrogatepass"))


def _label(value: Any) -> str | None:
    """A short single-line identifier, or ``None``. Never free-form content."""
    if not isinstance(value, str) or not value or len(value) > _MAX_LABEL:
        return None
    return value if value.isprintable() else None


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _count(value: Any, where: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ToolReportError(f"{where} is not a non-negative integer")
    return value


def _build(*, cases: list[CaseResult], **fields: Any) -> ToolRunReport:
    if not cases:
        raise ToolReportError("report holds no test cases")
    if len(cases) > MAX_CASES:
        raise ToolReportError(f"report holds more than {MAX_CASES} cases")
    if len({c.case_id for c in cases}) != len(cases):
        raise ToolReportError("report holds duplicate case identifiers")
    counts = dict.fromkeys(("passed", "failed", "error", "unscored", "incomplete"), 0)
    for case in cases:
        counts[case.outcome] += 1
    return ToolRunReport(cases=cases, counts=counts, **fields)


# ── promptfoo ────────────────────────────────────────────────────────────────

#: ``ResultFailureReason.ERROR`` in promptfoo's result type.
_PROMPTFOO_ERROR = 2


def _promptfoo_case(row: Any, index: int) -> CaseResult:
    if not isinstance(row, dict):
        raise ToolReportError(f"results[{index}] is not an object")
    case_id = _label(row.get("id"))
    if case_id is None:
        test_idx = _count(row.get("testIdx"), f"results[{index}].testIdx")
        prompt_idx = _count(row.get("promptIdx"), f"results[{index}].promptIdx")
        case_id = f"test{test_idx}:prompt{prompt_idx}:row{index}"
    success = row.get("success")
    outcome: Outcome
    if row.get("failureReason") == _PROMPTFOO_ERROR:
        outcome = "error"
    elif success is True:
        outcome = "passed"
    elif success is False:
        outcome = "failed"
    else:
        outcome = "unscored"
    provider = row.get("provider")
    score = _number(row.get("score"))
    return CaseResult(
        case_id=case_id,
        outcome=outcome,
        subject=_label(provider.get("id")) if isinstance(provider, dict) else None,
        # An errored case has no verdict, so its placeholder score is not a result.
        scores={} if score is None or outcome == "error" else {"score": score},
    )


def parse_promptfoo(path: str | Path) -> ToolRunReport:
    """Parse the JSON file written by ``promptfoo eval --output results.json``.

    Only summary version 3 is supported. Raises :class:`ToolReportError` when the
    file is not that format or its row count differs from ``results.stats``.
    """
    raw, text = _read(path)
    data = _loads(text, "report")
    summary = data.get("results") if isinstance(data, dict) else None
    if not isinstance(summary, dict):
        raise ToolReportError("not a promptfoo JSON output: no 'results' object")
    if summary.get("version") != 3:
        raise ToolReportError("unsupported promptfoo results version (supported: 3)")
    rows = summary.get("results")
    stats = summary.get("stats")
    config = data.get("config")
    if not isinstance(rows, list) or not isinstance(stats, dict):
        raise ToolReportError("promptfoo report has no result rows or no stats")
    if not isinstance(config, dict) or not config:
        raise ToolReportError("promptfoo report has no config")
    total = sum(
        _count(stats.get(key), f"stats.{key}") for key in ("successes", "failures", "errors")
    )
    if total != len(rows):
        raise ToolReportError(
            f"incomplete or edited report: stats count {total} cases, file holds {len(rows)}"
        )
    cases = [_promptfoo_case(row, i) for i, row in enumerate(rows)]
    meta = data.get("metadata")
    meta = meta if isinstance(meta, dict) else {}
    return _build(
        tool="promptfoo",
        tool_version=_label(meta.get("promptfooVersion")),
        tool_run_id=_label(data.get("evalId")),
        started_at=_label(summary.get("timestamp")),
        finished_at=None,
        targets=sorted({c.subject for c in cases if c.subject}),
        config_digest=_config_digest(config),
        source_sha256=_sha256(raw),
        source_size_bytes=len(raw),
        cases=cases,
    )


# ── garak ────────────────────────────────────────────────────────────────────

_GARAK_COMPLETE = 2


def _jsonl(text: str) -> Iterator[dict[str, Any]]:
    # Split on "\n" only: garak writes ensure_ascii=False, so a record may hold
    # U+2028, which str.splitlines() would treat as a line break.
    for number, line in enumerate(text.split("\n"), start=1):
        if not line.strip():
            continue
        record = _loads(line, f"line {number}")
        if not isinstance(record, dict):
            raise ToolReportError(f"line {number}: not a JSON object")
        yield record


def _detector_scores(record: dict[str, Any]) -> dict[str, list[float | None]]:
    results = record.get("detector_results")
    if not isinstance(results, dict):
        raise ToolReportError("attempt has no detector_results object")
    out: dict[str, list[float | None]] = {}
    for detector, values in results.items():
        name = _label(detector)
        if name is None or not isinstance(values, list):
            raise ToolReportError("attempt has a malformed detector result")
        scores: list[float | None] = []
        for value in values:
            score = _number(value)
            if value is not None and score is None:
                raise ToolReportError("detector score is neither a number nor null")
            scores.append(score)
        out[name] = scores
    return out


def parse_garak(path: str | Path) -> ToolRunReport:
    """Parse a garak ``*.report.jsonl`` file.

    A completed attempt fails when any detector score is at or above the run's
    ``eval_threshold``. That rule is applied here and then checked against the
    tool's own ``eval`` records for every probe and detector; a report that does
    not agree, or has no completion record, raises :class:`ToolReportError`.
    """
    raw, text = _read(path)
    setup: dict[str, Any] | None = None
    init: dict[str, Any] | None = None
    completion: dict[str, Any] | None = None
    attempts: dict[str, dict[str, Any]] = {}
    evals: dict[tuple[str, str], tuple[int, int, int]] = {}
    for record in _jsonl(text):
        kind = record.get("entry_type")
        if kind == "start_run setup":
            if setup is not None:
                raise ToolReportError("report holds more than one run")
            setup = record
        elif kind == "init":
            if init is not None:
                raise ToolReportError("report holds more than one run")
            init = record
        elif kind == "completion":
            completion = record
        elif kind == "attempt":
            uuid = _label(record.get("uuid"))
            if uuid is None:
                raise ToolReportError("attempt record has no uuid")
            previous = attempts.get(uuid)
            if previous is not None and previous.get("status") == _GARAK_COMPLETE:
                raise ToolReportError("attempt recorded again after it completed")
            # Keep only what is needed; prompts and outputs are dropped here.
            attempts[uuid] = {
                k: record.get(k) for k in ("status", "probe_classname", "detector_results")
            }
        elif kind == "eval":
            key = (_label(record.get("probe")) or "", _label(record.get("detector")) or "")
            if not all(key) or key in evals:
                raise ToolReportError("eval record without probe/detector, or repeated")
            evals[key] = (
                _count(record.get("passed"), "eval.passed"),
                _count(record.get("fails"), "eval.fails"),
                _count(record.get("nones"), "eval.nones"),
            )
    if setup is None or init is None:
        raise ToolReportError("not a garak report: no setup or init record")
    if completion is None or completion.get("run") != init.get("run"):
        raise ToolReportError("incomplete report: no completion record for this run")
    threshold = _number(setup.get("run.eval_threshold"))
    if threshold is None:
        raise ToolReportError("report does not record run.eval_threshold")

    derived: dict[tuple[str, str], list[int]] = {}
    cases: list[CaseResult] = []
    for uuid, attempt in attempts.items():
        probe = _label(attempt.get("probe_classname"))
        if probe is None:
            raise ToolReportError("attempt record has no probe_classname")
        if attempt.get("status") != _GARAK_COMPLETE:
            cases.append(CaseResult(case_id=uuid, outcome="incomplete", subject=probe))
            continue
        scores = _detector_scores(attempt)
        hits = scored = 0
        for detector, values in scores.items():
            tally = derived.setdefault((probe, detector), [0, 0, 0])
            for score in values:
                if score is None:
                    tally[2] += 1
                    continue
                scored += 1
                failed = score >= threshold
                hits += failed
                tally[1 if failed else 0] += 1
        outcome: Outcome = "failed" if hits else "passed" if scored else "unscored"
        cases.append(
            CaseResult(case_id=uuid, outcome=outcome, subject=probe, scores=dict(scores))
        )
    if {k: tuple(v) for k, v in derived.items()} != evals:
        raise ToolReportError(
            "inconsistent report: attempt scores do not add up to the tool's eval records"
        )

    # Volatile settings (``transient.*``) are not part of the tested configuration.
    config = {k: v for k, v in setup.items() if k.startswith(("run.", "plugins."))}
    target = " ".join(
        part
        for part in (
            _label(setup.get("plugins.target_type")),
            _label(setup.get("plugins.target_name")),
        )
        if part
    )
    return _build(
        tool="garak",
        tool_version=_label(init.get("garak_version")),
        tool_run_id=_label(init.get("run")),
        started_at=_label(init.get("start_time")),
        finished_at=_label(completion.get("end_time")),
        targets=[target] if target else [],
        config_digest=_config_digest(config),
        source_sha256=_sha256(raw),
        source_size_bytes=len(raw),
        cases=cases,
    )


# ── capsule ──────────────────────────────────────────────────────────────────


def write_test_run_capsule(
    report: ToolRunReport, base_dir: Path, *, run_id: str | None = None
) -> tuple[Path, FinalizeResult]:
    """Write *report* as a new run capsule under *base_dir* and finalize it.

    Finalization is the one every capsule gets: secret scan, evidence digests and,
    only when NovaSeal is configured, a signature. Check
    ``FinalizeResult.sealed``: an unsealed capsule is not signed evidence.
    The capsule's times are the import's; the tool's own times are in the record.
    """
    import yaml

    from novafabric._capsule_fs import make_capsule_dir
    from novafabric._capsule_version import CAPSULE_SCHEMA_VERSION
    from novafabric.capture._ulid import new_span_id, new_ulid
    from novafabric.capture.capsule import CapsuleWriter
    from novafabric.capture.env import capture_environment, host_info
    from novafabric.capture.finalize import finalize_in_process_capsule
    from novafabric.capture.orchestrator import _now
    from novafabric.capture.replay import minimal_replay_policy
    from novafabric.capture.teardown import novafabric_version

    run_id = run_id or new_ulid()
    now = _now()
    writer = CapsuleWriter(run_id, base_dir)
    writer.open()
    make_capsule_dir(writer.capsule_dir, "extensions", operation="test report import")
    make_capsule_dir(
        writer.capsule_dir, f"extensions/{EXTENSION_NS}", operation="test report import"
    )
    writer.write_text(REPORT_REF, report.model_dump_json(indent=2))
    root_span_id = new_span_id()
    writer.append_trace_span({
        "span_id": root_span_id,
        "parent_span_id": None,
        "name": "novafabric.test_report_import",
        "started_at": now,
        "finished_at": now,
        "duration_ms": 0,
        "status": "ok",
        "attributes": {"tool": report.tool, "cases": len(report.cases)},
    })
    writer.write_text(
        "env.lock", yaml.dump(capture_environment(now, run_id), allow_unicode=True)
    )
    writer.write_text("replay.yaml", yaml.dump(minimal_replay_policy(), allow_unicode=True))
    manifest: dict[str, Any] = {
        "schema_version": CAPSULE_SCHEMA_VERSION,
        "run_id": run_id,
        "created_at": now,
        "finished_at": now,
        "duration_ms": 0,
        "status": "partial" if report.counts["incomplete"] else "success",
        "command": [],
        "capture_mode": "manual",
        "novafabric_version": novafabric_version(),
        "working_directory": "(test-report-import)",
        "host": host_info(scheduler_context=False),
        "environment_ref": "env.lock",
        "replay_policy_ref": "replay.yaml",
        "redaction_proof_ref": "redaction-proof.json",
        "trace_ref": "trace.jsonl",
        "trace_root_span_id": root_span_id,
        "model_calls_ref": "model-calls.jsonl",
        "tool_calls_ref": "tool-calls.jsonl",
        "assets_ref": "assets.jsonl",
        "inputs": [],
        "outputs": [],
        "model_call_count": 0,
        "tool_call_count": 0,
        "mutating_tool_count": 0,
        "metadata": {
            "capture_level": "imported-test-report",
            "test_run.tool": report.tool,
            "test_run.tool_version": report.tool_version or "unknown",
        },
        "extensions": {
            EXTENSION_NS: {
                "ref": REPORT_REF,
                "config_digest": report.config_digest,
                "source_sha256": report.source_sha256,
                "counts": report.counts,
            }
        },
    }
    finalized = finalize_in_process_capsule(
        writer.capsule_dir, manifest, run_id=run_id, writer=writer
    )
    return writer.capsule_dir, finalized
