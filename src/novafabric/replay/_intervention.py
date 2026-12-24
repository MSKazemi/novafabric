# src/novafabric/replay/_intervention.py
"""Intervention (counterfactual) replay — ADR-0086, gap-005. Experimental.

The caller supplies an :class:`InterventionSpec` — one target selector plus
exactly one substitution — and the engine replays the capsule with the
substitution applied, re-executing downstream steps under mocked-replay
semantics (ADR-0012 fully inherited).  The output is a minimal Run Capsule
marked ``replay_mode: intervention`` so it can never be mistaken for an
original run, and it is diffable with the existing structural Diff.

Optional check-functions are named per-step assertions evaluated against the
post-substitution event streams; failures are reported by name and never
silently swallowed; ``fatal: true`` aborts the replay.
"""

from __future__ import annotations

import copy
import json
import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field, model_validator

from novafabric import _bounded_yaml
from novafabric._decode_error import without_document
from novafabric.capture.hooks._reply_blocks import CONTENT_BLOCKS_EXT
from novafabric.capture.secrets import redact_json_strings, redact_secrets_in_text
from novafabric.replay._result_content import (
    CHECK_VALUE_DOMAIN,
    ResultContent,
    resolve_result_content,
)

logger = logging.getLogger(__name__)


class InterventionError(Exception):
    """Base class for intervention replay errors."""


class InterventionSpecError(InterventionError):
    """Raised when the intervention spec file is missing or malformed."""


class InterventionTargetNotFoundError(InterventionError):
    """Raised when the target selector matches no captured event."""


class InterventionTarget(BaseModel):
    """Selects exactly one captured event by index or span id."""

    stream: Literal["model-calls", "tool-calls"] = "model-calls"
    event_index: int | None = None
    span_id: str | None = None

    @model_validator(mode="after")
    def _exactly_one_selector(self) -> "InterventionTarget":
        if (self.event_index is None) == (self.span_id is None):
            raise ValueError(
                "target must set exactly one of event_index or span_id"
            )
        return self


class CheckFunction(BaseModel):
    """A named per-step assertion over the post-substitution event streams."""

    name: str
    stream: Literal["model-calls", "tool-calls"] = "model-calls"
    event_index: int
    field: str = Field(..., description="Dotted path into the event record")
    equals: Any | None = None
    contains: str | None = None
    fatal: bool = False

    @model_validator(mode="after")
    def _exactly_one_assertion(self) -> "CheckFunction":
        if (self.equals is None) == (self.contains is None):
            raise ValueError("check must set exactly one of equals or contains")
        return self


class CheckOutcome(BaseModel):
    """Result of one check-function evaluation — reported, never swallowed."""

    name: str
    passed: bool
    detail: str
    # Set only when the compared values are withheld; unset fields are not written.
    content_withheld: bool | None = None
    expected_digest: dict[str, str] | None = None
    actual_digest: dict[str, str] | None = None
    digest_unavailable: str | None = None


class InterventionSpec(BaseModel):
    """One target + exactly one substitution (+ optional checks)."""

    target: InterventionTarget
    replace_model_response: Any | None = None
    replace_tool_result: Any | None = None
    mutate_payload: dict[str, Any] | None = None
    checks: list[CheckFunction] = Field(default_factory=list)

    @model_validator(mode="after")
    def _exactly_one_substitution(self) -> "InterventionSpec":
        set_count = sum(
            1
            for v in (
                self.replace_model_response,
                self.replace_tool_result,
                self.mutate_payload,
            )
            if v is not None
        )
        if set_count != 1:
            raise ValueError(
                "spec must set exactly one of replace_model_response, "
                "replace_tool_result, mutate_payload"
            )
        if (
            self.replace_tool_result is not None
            and self.target.stream != "tool-calls"
        ):
            raise ValueError("replace_tool_result requires target.stream=tool-calls")
        if (
            self.replace_model_response is not None
            and self.target.stream != "model-calls"
        ):
            raise ValueError(
                "replace_model_response requires target.stream=model-calls"
            )
        return self

    def describe(self) -> dict[str, Any]:
        """Metadata block recorded in the intervention output capsule."""
        substitution = (
            "replace_model_response"
            if self.replace_model_response is not None
            else "replace_tool_result"
            if self.replace_tool_result is not None
            else "mutate_payload"
        )
        return {
            "stream": self.target.stream,
            "selector": (
                {"event_index": self.target.event_index}
                if self.target.event_index is not None
                else {"span_id": self.target.span_id}
            ),
            "substitution": substitution,
            "check_count": len(self.checks),
        }


def load_intervention_spec(path: Path | None) -> InterventionSpec:
    """Load and validate a spec file; all failures are named errors."""
    if path is None:
        raise InterventionSpecError(
            "intervention mode requires --intervention-file"
        )
    try:
        raw = _bounded_yaml.safe_load(path.read_text())
    except OSError as exc:
        raise InterventionSpecError(f"cannot read spec file: {exc}") from exc
    except UnicodeDecodeError as exc:
        # A ValueError, not an OSError: a spec saved as UTF-16 (or a binary file
        # passed by mistake) used to escape the CLI as a traceback.
        raise InterventionSpecError(
            f"spec file is not readable text: {exc}"
        ) from without_document(exc)
    except yaml.YAMLError as exc:
        raise InterventionSpecError(f"spec file is not valid YAML: {exc}") from exc
    if not isinstance(raw, dict):
        raise InterventionSpecError("spec file must contain a YAML mapping")
    try:
        return InterventionSpec.model_validate(raw)
    except ValueError as exc:
        raise InterventionSpecError(f"invalid intervention spec: {exc}") from exc


def _find_target_index(
    spec: InterventionSpec, events: list[dict[str, Any]]
) -> int:
    target = spec.target
    if target.event_index is not None:
        if 0 <= target.event_index < len(events):
            return target.event_index
        raise InterventionTargetNotFoundError(
            f"event_index {target.event_index} out of range for "
            f"{target.stream} (stream has {len(events)} events)"
        )
    for i, record in enumerate(events):
        if record.get("span_id") == target.span_id:
            return i
    raise InterventionTargetNotFoundError(
        f"no event in {target.stream} with span_id {target.span_id!r}"
    )


def apply_intervention(
    spec: InterventionSpec,
    model_calls: list[dict[str, Any]],
    tool_calls: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int]:
    """Return (mutated model_calls, mutated tool_calls, matched index).

    The input lists are never mutated (the source capsule stays read-only).
    """
    model_calls = copy.deepcopy(model_calls)
    tool_calls = copy.deepcopy(tool_calls)
    events = model_calls if spec.target.stream == "model-calls" else tool_calls
    idx = _find_target_index(spec, events)
    record = events[idx]
    if spec.replace_model_response is not None:
        record["gen_ai.response.choices"] = _served_choices(spec.replace_model_response)
        # The recorded thinking and other blocks belong to the reply being replaced.
        extensions = record.get("extensions")
        if isinstance(extensions, dict):
            extensions.pop(CONTENT_BLOCKS_EXT, None)
    elif spec.replace_tool_result is not None:
        record["result"] = spec.replace_tool_result
    else:
        assert spec.mutate_payload is not None
        record.update(copy.deepcopy(spec.mutate_payload))
    record["intervened"] = True
    return model_calls, tool_calls, idx


def _served_choices(value: Any) -> list[dict[str, Any]]:
    """``replace_model_response`` as the ``gen_ai.response.choices`` replay serves.

    Review replay-lineage-registry-05: the value used to be written to a
    ``response`` field that the mocked-replay dispatcher never reads — it serves
    ``gen_ai.response.choices`` for every provider — so the re-run got the
    recorded answer while the result said the substitution was delivered.
    Accepted: a string (the assistant's text), a message mapping with
    ``content`` (and optionally ``role``, ``tool_calls``, ``finish_reason``), or
    a list of choices. Anything else cannot be served and is refused.
    """
    if isinstance(value, str):
        value = {"content": value}
    if isinstance(value, dict) and ("content" in value or "tool_calls" in value):
        message: dict[str, Any] = {"role": value.get("role", "assistant"),
                                   "content": value.get("content")}
        if "tool_calls" in value:
            message["tool_calls"] = copy.deepcopy(value["tool_calls"])
        finish = value.get("finish_reason", "tool_calls" if "tool_calls" in value else "stop")
        return [{"index": 0, "message": message, "finish_reason": finish}]
    if (
        isinstance(value, list)
        and value
        and all(isinstance(c, dict) and isinstance(c.get("message"), dict) for c in value)
    ):
        return [
            {"index": c.get("index", i), "finish_reason": c.get("finish_reason", "stop"),
             **copy.deepcopy(c)}
            for i, c in enumerate(value)
        ]
    raise InterventionSpecError(
        "replace_model_response must be the response text, a message with 'content' "
        "(or 'tool_calls'), or a list of choices with a 'message' each — replay cannot "
        f"serve {type(value).__name__} {value!r}"
    )


def _resolve_field(record: dict[str, Any], dotted: str) -> Any:
    """Follow a dotted path; a numeric part indexes a list, so a check can reach
    ``gen_ai.response.choices.0.message.content``. Record keys themselves may contain
    dots (``gen_ai.response.choices``): the longest matching key is taken first."""
    parts = dotted.split(".")
    current: Any = record
    i = 0
    while i < len(parts):
        if isinstance(current, list):
            if not parts[i].isdigit() or int(parts[i]) >= len(current):
                return None
            current = current[int(parts[i])]
            i += 1
            continue
        if not isinstance(current, dict):
            return None
        for j in range(len(parts), i, -1):
            key = ".".join(parts[i:j])
            if key in current:
                current = current[key]
                i = j
                break
        else:
            return None
    return current


def _detail(check: CheckFunction, record: dict[str, Any], value: Any) -> str:
    """What the check compared, secret-redacted. It is written to disk; the check
    itself is decided on the raw values."""
    # The whole record, so a rule that needs a key name sees it.
    shown = _resolve_field(redact_json_strings(record), check.field)
    if shown is None and value is not None:  # the redacted record lost the path
        shown = redact_json_strings(value)
    name = check.field.rsplit(".", 1)[-1]
    wanted = check.equals if check.equals is not None else check.contains
    wanted = next(iter(redact_json_strings({name: wanted}).values()))
    if check.equals is not None:
        detail = f"{check.field} == {wanted!r}: got {shown!r}"
    else:
        detail = f"{wanted!r} in {check.field}: got {shown!r}"
    return redact_secrets_in_text(detail)


def _outcome(
    check: CheckFunction,
    name: str,
    passed: bool,
    record: dict[str, Any],
    value: Any,
    content: ResultContent,
) -> CheckOutcome:
    """The outcome as it is written: the compared values, or digests of them."""
    if content.keep:
        return CheckOutcome(name=name, passed=passed, detail=_detail(check, record, value))
    wanted = check.equals if check.equals is not None else check.contains
    relation = "==" if check.equals is not None else "contains"
    extra: dict[str, Any] = {}
    content.add_digest(extra, "expected_digest", wanted, CHECK_VALUE_DOMAIN)
    content.add_digest(extra, "actual_digest", value, CHECK_VALUE_DOMAIN)
    return CheckOutcome(
        name=name,
        passed=passed,
        detail=redact_secrets_in_text(f"{check.field} {relation}: values withheld"),
        content_withheld=True,
        **extra,
    )


def run_checks(
    checks: list[CheckFunction],
    model_calls: list[dict[str, Any]],
    tool_calls: list[dict[str, Any]],
    content: ResultContent | None = None,
) -> list[CheckOutcome]:
    """Evaluate every check; failures are reported, never swallowed.

    Each check is decided on the raw values. *content* says whether the outcome
    states them or their digests (default: as the capture level says).
    """
    content = content or resolve_result_content()
    outcomes: list[CheckOutcome] = []
    for check in checks:
        name = redact_secrets_in_text(check.name)  # spec text, written to disk
        events = model_calls if check.stream == "model-calls" else tool_calls
        if not 0 <= check.event_index < len(events):
            outcomes.append(
                CheckOutcome(
                    name=name,
                    passed=False,
                    detail=(
                        f"event_index {check.event_index} out of range for "
                        f"{check.stream}"
                    ),
                )
            )
            continue
        value = _resolve_field(events[check.event_index], check.field)
        if check.equals is not None:
            passed = value == check.equals
        else:
            passed = check.contains is not None and isinstance(value, str) and (
                check.contains in value
            )
        outcomes.append(
            _outcome(check, name, passed, events[check.event_index], value, content)
        )
    return outcomes


def _stored_without_payloads(record: Any) -> bool:
    """Whether capture kept only digests of this tool record (level below forensic)."""
    from novafabric.capture import _tool_codec as codec
    from novafabric.capture.hooks._python_tool import PAYLOADS_OFF_REASON

    ext = record.get("extensions") if isinstance(record, dict) else None
    return isinstance(ext, dict) and (
        codec.ARGUMENTS_DIGEST_EXT in ext
        or codec.RESULT_DIGEST_EXT in ext
        or PAYLOADS_OFF_REASON in str(ext.get(codec.NOT_SERVABLE_REASON_EXT, ""))
    )


def _digests_only(recorded: dict[str, Any], record: dict[str, Any]) -> dict[str, Any]:
    """*record* with what the substitution put into it replaced as capture would
    have: digests for the arguments and result, no error message."""
    from novafabric.capture import _tool_codec as codec
    from novafabric.capture.record import _error_message

    out = dict(record)
    ext = out.get("extensions")
    ext = dict(ext if isinstance(ext, dict) else recorded["extensions"])
    if out.get("arguments"):
        ext[codec.ARGUMENTS_DIGEST_EXT] = codec.redacted_arguments_digest(out["arguments"])
        out["arguments"] = {}
    if out.get("result") is not None:
        digest = codec.encode_result(out["result"], keep_value=False).digest
        ext.pop(codec.RESULT_DIGEST_EXT, None)  # it was the replaced result's
        if digest:
            ext[codec.RESULT_DIGEST_EXT] = digest
        out["result"] = None
    error = out.get("error")
    if isinstance(error, dict) and "message" in error:
        out["error"] = {**error, "message": _error_message(str(error["message"]))}
    elif error is not None and not isinstance(error, dict):
        out["error"] = _error_message(str(error))
    out["extensions"] = ext
    return out


def write_intervention_capsule(
    result_dir: Path,
    replay_id: str,
    source_run_id: str,
    source_manifest: dict[str, Any],
    spec: InterventionSpec,
    matched_index: int,
    model_calls: list[dict[str, Any]],
    tool_calls: list[dict[str, Any]],
    check_outcomes: list[CheckOutcome],
    finish: Callable[[str | None], None],
    *,
    source_tool_calls: list[dict[str, Any]],
    keep_content: bool,
    masking_pipeline: Any = None,
) -> None:
    """Write the output as a minimal, diffable Run Capsule.

    Hard-marked: ``replay_mode: intervention`` + an ``intervention`` block so
    the output can never be mistaken for an original run.

    A substitution comes from the spec and not from a scanned capsule, so the
    capsule is finalized like every in-process capsule (secret scan, manifest
    redaction, digests, opt-in seal); the workload was already given the value as
    written. A capsule that could not be scanned is removed.

    The capsule keeps no more of a substitution than capture would: inline media
    becomes references (ADR-0125), and unless *keep_content*, a tool record that
    capture stored as digests only (see *source_tool_calls*) stays that way.
    Checks were already decided on the values as written.

    *finish* writes ``replay_result.yaml``, the capsule's last file. It is called
    once, before the seal, with ``None``, or with why the capsule was removed.
    What it raises is raised here.
    """
    from novafabric.capture.capsule import CapsuleWriter
    from novafabric.capture.finalize import finalize_in_process_capsule
    from novafabric.capture.media import annotate_model_call_media
    from novafabric.replay._replay_capsule import remove_unscanned_files, unmasked_removed

    manifest: dict[str, Any] = {
        "run_id": replay_id,
        "replay_mode": "intervention",
        "replay_of_run_id": source_run_id,
        "command": source_manifest.get("command", []),
        "intervention": {
            **spec.describe(),
            "matched_event_index": matched_index,
            "checks": [o.model_dump(exclude_none=True) for o in check_outcomes],
        },
        "redaction_proof_ref": "redaction-proof.json",
    }
    writer = CapsuleWriter(
        run_id=result_dir.name, base_dir=result_dir.parent,
        masked=masking_pipeline is not None,
    )
    writer.open()
    with unmasked_removed(result_dir, masking_pipeline):
        for record in model_calls:
            annotate_model_call_media(record, result_dir, writer.run_settings.media)
        if not keep_content:  # the two lists are index-aligned (apply_intervention)
            tool_calls = [
                _digests_only(recorded, record) if _stored_without_payloads(recorded) else record
                for recorded, record in zip(source_tool_calls, tool_calls, strict=True)
            ]
        for name, events in (("model-calls.jsonl", model_calls), ("tool-calls.jsonl", tool_calls)):
            writer.write_text(name, "".join(json.dumps(e) + "\n" for e in events))
        finished: list[bool] = []
        failed: list[Exception] = []

        def _last_file() -> None:
            finished.append(True)
            try:
                finish(None)
            except Exception as exc:  # finalization swallows it; the replay must not
                failed.append(exc)
                raise

        finalize_in_process_capsule(
            result_dir, manifest, run_id=replay_id, writer=writer, before_digests=_last_file,
            masking_pipeline=masking_pipeline,
        )
    if failed:
        raise failed[0]
    if not (result_dir / "redaction-proof.json").is_file():  # never leave it unscanned
        step = "secret scan" if masking_pipeline is None else "secret scan or masking"
        reason = f"the {step} of the intervention capsule did not complete"
        logger.warning("novafabric: %s; capsule removed", reason)
        remove_unscanned_files(result_dir)
        finish(reason)
    elif not finished:  # finalization stopped early; the capsule is unsealed
        finish(None)
