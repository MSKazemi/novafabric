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

"""What an Inspect export says about a run NovaFabric captured itself.

Outcome, model and token usage, from ``capsule.yaml``, ``model-calls.jsonl`` and the
model calls ``capture-health.json`` says were lost.
No prompt, response or error text is read into the export.

Inspect's ``ModelUsage`` defaults every count to 0, so it cannot say "not
reported": a model with even one call whose tokens are unknown gets **no** usage
entry and is named in :attr:`CapturedRun.unknown_usage` instead.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from novafabric._capsule_fs import CapsuleRequiredFileError
from novafabric._capsule_incomplete import health_report_unwritten
from novafabric._capsule_manifest import read_capsule_manifest
from novafabric.capture.record_roles import (
    count_logical_model_calls_in_file,
    count_unpaired_model_calls_in_file,
    read_logical_model_calls,
)
from novafabric.cost.pricing_catalog import (
    _is_gemini_record,
    measured_tokens,
    tokens_incomplete,
)
from novafabric.evidence.completeness import _HEALTH_REPORT, _health_drops

_MODEL_CALLS = "model-calls.jsonl"
#: Capsule status → Inspect status. ``partial`` has no counterpart: like any other
#: unfinished run it reads as ``started``, never as a success.
_STATUS = {"success": "success", "failure": "error", "aborted": "cancelled"}
_TYPE_NAME_RE = re.compile(r"^[A-Za-z_][\w.]{0,99}$")


@dataclass(frozen=True)
class CapturedRun:
    """The run facts an Inspect log has a place for."""

    run_id: str
    run_status: str
    created_at: str
    finished_at: str
    duration_s: float | None
    model: str | None
    error: dict[str, str] | None
    usage: dict[str, dict[str, int]] = field(default_factory=dict)
    #: ``model -> {"calls", "calls_without_usage"}``; a call that could not be read
    #: has no model and is counted under ``novafabric/unknown``.
    unknown_usage: dict[str, dict[str, int]] = field(default_factory=dict)
    #: The report of lost calls is damaged or was removed: how many are missing is not known.
    lost_calls_unknown: bool = False

    @property
    def inspect_status(self) -> str:
        return _STATUS.get(self.run_status, "started")

    @property
    def usage_state(self) -> str:
        """``recorded``, ``partly-unknown``, ``unknown`` or ``no-model-calls``."""
        if self.lost_calls_unknown:
            return "unknown"
        if self.unknown_usage:
            return "partly-unknown" if self.usage else "unknown"
        return "recorded" if self.usage else "no-model-calls"


def _count(value: object) -> int:
    return value if type(value) is int and value >= 0 else 0


def _call_usage(call: Mapping[str, Any]) -> dict[str, int] | None:
    """One call as Inspect ``ModelUsage`` fields; None when its tokens are not known.

    Inspect's ``input_tokens`` leaves out cached tokens. OpenAI and Gemini count
    them inside the input, Anthropic beside it; for any other provider the input is
    passed on as reported and no cache count is claimed.
    """
    read, written = measured_tokens(call)
    if tokens_incomplete(call) or read is None:
        return None
    written = written or 0  # an embeddings reply: its total is its input
    block = call.get("nova.usage")
    block = block if isinstance(block, Mapping) else {}
    system = call.get("gen_ai.system")
    usage: dict[str, int] = {}
    total = read + written
    if system == "anthropic":
        for name, target in (
            ("cached_tokens", "input_tokens_cache_read"),
            ("cache_write_tokens", "input_tokens_cache_write"),
        ):
            if name in block:
                usage[target] = _count(block[name])
                total += usage[target]
    elif "cached_tokens" in block and (system == "openai" or _is_gemini_record(call)):
        cached = min(_count(block["cached_tokens"]), read)
        usage["input_tokens_cache_read"] = cached
        read -= cached
    if "reasoning_tokens" in block:
        usage["reasoning_tokens"] = _count(block["reasoning_tokens"])
    return {
        "input_tokens": read,
        "output_tokens": written,
        "total_tokens": max(total, _count(block.get("total_tokens"))),
        **usage,
    }


def _model_of(call: Mapping[str, Any]) -> str | None:
    for key in ("gen_ai.request.model", "gen_ai.response.model"):
        value = call.get(key)
        if isinstance(value, str) and value:
            return value
    return None


def _usage(
    calls: list[dict[str, Any]], unread: int, *, lost_unknown: bool = False
) -> tuple[dict[str, dict[str, int]], dict[str, dict[str, int]]]:
    """``(usage, unknown_usage)`` per model."""
    by_model: dict[str, list[dict[str, int] | None]] = {}
    for call in calls:
        by_model.setdefault(_model_of(call) or "novafabric/unknown", []).append(
            _call_usage(call)
        )
    usage: dict[str, dict[str, int]] = {}
    unknown: dict[str, dict[str, int]] = {}
    for model, counts in by_model.items():
        missing = sum(1 for c in counts if c is None)
        # A call that could not be read may belong to any model: no total is whole.
        if missing or unread or lost_unknown:
            unknown[model] = {"calls": len(counts), "calls_without_usage": missing}
            continue
        total: dict[str, int] = {}
        for one in counts:
            for name, value in (one or {}).items():
                total[name] = total.get(name, 0) + value
        usage[model] = total
    if unread:
        entry = unknown.setdefault(
            "novafabric/unknown", {"calls": 0, "calls_without_usage": 0}
        )
        entry["calls"] += unread
        entry["calls_without_usage"] += unread
    return usage, unknown


def _lost_calls(capsule_dir: Path, manifest: Mapping[str, Any]) -> int | None:
    """Model calls capture lost, or None when the report of them cannot be used.

    A run that lost nothing writes no report, so its absence means 0, unless the
    manifest's digests list the file: then it was written and has been removed.
    """
    if health_report_unwritten(dict(manifest)) is not None:
        return None
    try:
        lost = _health_drops(capsule_dir).get(_MODEL_CALLS, 0)
    except CapsuleRequiredFileError:
        return None
    digests = manifest.get("evidence_digests")
    listed = isinstance(digests, Mapping) and _HEALTH_REPORT in digests
    if listed and not (capsule_dir / _HEALTH_REPORT).exists():
        return None
    return lost


def _error(status: str, manifest: Mapping[str, Any]) -> dict[str, str] | None:
    """Inspect ``EvalError`` for a run that did not succeed; its text is not copied."""
    if status == "success":
        return None
    detail = []
    block = manifest.get("error")
    kind = block.get("type") if isinstance(block, Mapping) else None
    if isinstance(kind, str) and _TYPE_NAME_RE.match(kind):
        detail.append(kind)
    if type(code := manifest.get("exit_code")) is int:
        detail.append(f"exit code {code}")
    message = f"run {status}" + (f" ({', '.join(detail)})" if detail else "")
    return {
        "message": f"{message}; error text not copied by the NovaFabric export",
        "traceback": "",
        "traceback_ansi": "",
    }


def read_captured_run(capsule_dir: Path) -> CapturedRun | None:
    """The run *capsule_dir* records, or None when its manifest states no outcome.

    Raises:
        CapsuleManifestError: the manifest is present but unusable.
        CapsuleRequiredFileError: ``model-calls.jsonl`` is present but unusable.
    """
    manifest = read_capsule_manifest(capsule_dir, operation="Inspect export")
    if manifest is None:
        return None
    data = manifest.data
    status, run_id = data.get("status"), data.get("run_id")
    if not isinstance(run_id, str) or not run_id:
        return None
    if status not in (*_STATUS, "partial"):
        return None
    path = capsule_dir / _MODEL_CALLS
    calls = read_logical_model_calls(path, required=True)
    recorded = count_logical_model_calls_in_file(path, required=True)
    stated = _count(data.get("model_call_count"))
    # An older manifest counted a proxied call twice; that is not a lost call.
    if stated > recorded and stated == count_unpaired_model_calls_in_file(path, required=True):
        stated = recorded
    # Lines that do not parse, and calls the manifest counts but the file lacks.
    unread = max(recorded, stated) - len(calls)
    lost = _lost_calls(capsule_dir, data)
    usage, unknown = _usage(calls, unread + (lost or 0), lost_unknown=lost is None)
    models = {_model_of(call) for call in calls}
    duration = data.get("duration_ms")
    return CapturedRun(
        run_id=run_id,
        run_status=status,
        created_at=str(data.get("created_at") or ""),
        finished_at=str(data.get("finished_at") or ""),
        duration_s=(
            duration / 1000
            if isinstance(duration, (int, float)) and not isinstance(duration, bool)
            else None
        ),
        model=(
            None if not models - {None}
            else "novafabric/multiple" if len(models) > 1
            else next(iter(models))
        ),
        error=_error(status, data),
        usage=usage,
        unknown_usage=unknown,
        lost_calls_unknown=lost is None,
    )
