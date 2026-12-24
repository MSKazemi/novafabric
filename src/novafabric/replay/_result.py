from __future__ import annotations

import re
from dataclasses import dataclass, fields, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

if TYPE_CHECKING:
    from novafabric.masking import MaskingPipeline


@dataclass
class ReplayResult:
    replay_id: str
    replay_of_run_id: str
    mode: str
    status: str  # "success" | "failure" | "aborted" | "dry_run"
    start_time: str
    end_time: str
    duration_ms: int
    policy_flags_used: list[str]
    env_warnings: list[dict[str, str]]
    # In `mocked` mode (ADR-0300): model responses the dispatcher actually
    # served from the capsule, counted from its event log -- not the capsule's
    # record count. Other modes keep their pre-0300 meaning (see ADR-0261 for
    # the open forensic-mode note).
    model_calls_mocked: int = 0
    # ADR-0261/ADR-0300: tool responses actually SERVED FROM THE CAPSULE. Only
    # `mocked` mode installs a tool dispatcher, and only on the
    # `mcp.ClientSession.call_tool` surface; every other path reports 0.
    tool_calls_mocked: int = 0
    # ADR-0261/ADR-0300, additive and optional: recorded tool calls on a surface
    # a tool dispatcher can serve (MCP tools/call). Not a claim that any were.
    tool_calls_available: int | None = None
    # ADR-0300, additive and optional: every tool call the capsule recorded,
    # whatever its surface (the pre-0300 value of `tool_calls_available`).
    tool_calls_recorded: int | None = None
    # ADR-0300, additive and optional, `mocked` mode only.
    model_calls_available: int | None = None  # servable recorded responses
    model_calls_unmatched: int | None = None  # calls with no recorded answer
    # ADR-0319, additive and optional, `mocked` mode only: recorded model calls
    # on a surface mocked replay cannot serve (not served from the capsule).
    model_calls_not_servable: int | None = None
    tool_calls_live: int | None = None  # intercepted-surface calls run live
    tool_calls_unmatched: int | None = None  # intercepted-surface calls refused
    queues_fully_consumed: bool | None = None
    divergence_reason: str | None = None
    replay_contract: dict[str, Any] | None = None
    exit_code: int | None = None
    error: dict[str, Any] | None = None
    # semantic-mode fields
    similarity_score: float | None = None
    matched_run_id: str | None = None
    # intervention-mode fields (ADR-0086)
    intervention: dict[str, Any] | None = None
    # exact-mode fields
    exact_eligible: bool | None = None
    exact_hash_count: int | None = None
    exact_reasons: list[str] | None = None
    # tool-call schema drift findings (ADR-0128; additive, optional)
    schema_drift: list[dict[str, Any]] | None = None
    # "not_checked": some tool schema was not evaluated (regex keywords in server
    # replays, or a check that did not finish), so an absent `schema_drift` does
    # not cover it. Additive, optional.
    schema_drift_check: str | None = None
    # ADR-0321, additive and optional, `mocked` mode: outcome equivalence with
    # the recorded run (`verdict` + `checks`). `status` keeps its meaning (how
    # the replayed process ended): a faithful replay of a run that failed is
    # `status: failure` with `fidelity.verdict: faithful`.
    fidelity: dict[str, Any] | None = None
    # ADR-0321: the replay capsule beside this result (`nova diff` input).
    replay_capsule_ref: str | None = None
    # ADR-0322, additive and optional, `mocked --hermetic` only: how the replayed
    # process tree was isolated. Absent (never `enabled: false`) without the flag.
    hermetic: dict[str, Any] | None = None
    # ADR-0332, additive and optional, `mocked` and `intervention`: the capsule's
    # seal state before anything was served (`state`, `reason?`).
    capsule_seal: dict[str, str] | None = None

    def as_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "schema_version": "0.1.0",
            "replay_id": self.replay_id,
            "replay_of_run_id": self.replay_of_run_id,
            "mode": self.mode,
            "status": self.status,
            "start_time": self.start_time,
            "end_time": self.end_time,
            "duration_ms": self.duration_ms,
            "policy_flags_used": self.policy_flags_used,
            "env_warnings": self.env_warnings,
            "model_calls_mocked": self.model_calls_mocked,
            "tool_calls_mocked": self.tool_calls_mocked,
        }
        for name in (
            "tool_calls_available",
            "tool_calls_recorded",
            "model_calls_available",
            "model_calls_unmatched",
            "model_calls_not_servable",
            "tool_calls_live",
            "tool_calls_unmatched",
            "queues_fully_consumed",
            "divergence_reason",
            "replay_contract",
        ):
            value = getattr(self, name)
            if value is not None:
                d[name] = value
        if self.exit_code is not None:
            d["exit_code"] = self.exit_code
        if self.error is not None:
            d["error"] = self.error
        if self.similarity_score is not None:
            d["similarity_score"] = self.similarity_score
        if self.matched_run_id is not None:
            d["matched_run_id"] = self.matched_run_id
        if self.intervention is not None:
            d["intervention"] = self.intervention
        if self.exact_eligible is not None:
            d["exact_eligible"] = self.exact_eligible
        if self.exact_hash_count is not None:
            d["exact_hash_count"] = self.exact_hash_count
        if self.exact_reasons is not None:
            d["exact_reasons"] = self.exact_reasons
        if self.schema_drift is not None:
            d["schema_drift"] = self.schema_drift
        if self.schema_drift_check is not None:
            d["schema_drift_check"] = self.schema_drift_check
        if self.fidelity is not None:
            d["fidelity"] = self.fidelity
        if self.replay_capsule_ref is not None:
            d["replay_capsule_ref"] = self.replay_capsule_ref
        if self.hermetic is not None:
            d["hermetic"] = self.hermetic
        if self.capsule_seal is not None:
            d["capsule_seal"] = self.capsule_seal
        return d


#: The fields whose text comes from the run or the replayed process. Ids, mode,
#: status and times are the replay's own and stay readable.
_RUN_TEXT_FIELDS = (
    "env_warnings",
    "divergence_reason",
    "replay_contract",
    "error",
    "intervention",
    "exact_reasons",
    "schema_drift",
    "fidelity",
    "hermetic",
)


#: Keys whose string values NovaFabric itself defines. A reader, an exit code or an
#: attestation decides on them, so no masker sees them: one that rewrote a verdict
#: (or failed on it) would turn ``diverged`` into "not compared". Every other string
#: is masked, so that a field added later is covered until it is listed here.
_OWN_KEYS = frozenset({
    "alg", "by", "comparison", "control", "counting", "decision", "digest",
    "digest_unavailable", "divergence_policy", "field", "filesystem", "finding",
    "interception_surfaces",
    "key_id", "keyword", "kind", "mechanism", "mode", "network", "network_call_surface",
    "network_observation_coverage", "network_observation_gaps",
    "network_observation_scope", "normalization", "normalizer", "not_enforced", "policy",
    "role", "rule", "severity", "stream", "substitution", "surface", "type",
    "unserved_network_policy", "verdict",
})
#: Own values under a key that elsewhere holds the run's text (an intervention
#: check's ``name`` is the spec's).
_OWN_PATH = re.compile(
    r"fidelity\.checks\[\d+\]\.(name|uncompared\[\d+\]\.reason)"
    r"|replay_contract\.tool_calls_undeclared\[\d+\]\.outcome"
)
_STREAM_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")


def _is_own_value(path: str, value: str) -> bool:
    leaf = path.rsplit(".", 1)[-1].split("[", 1)[0]
    return (
        leaf in _OWN_KEYS
        or _OWN_PATH.fullmatch(path) is not None
        or _STREAM_DIGEST.fullmatch(value) is not None
    )


def masked_by_maskers(
    result: ReplayResult, pipeline: MaskingPipeline | None
) -> ReplayResult:
    """*result* with the project's maskers (ADR-0135) over its run-derived text:
    messages, notes, names and paths, never the replay's own vocabulary.

    ``replay_result.yaml`` is written after the replay capsule's redaction proof,
    so what a masker changes here is not listed in that proof.
    """
    if pipeline is None:
        return result
    values = {
        name: getattr(result, name)
        for name in _RUN_TEXT_FIELDS
        if getattr(result, name) is not None
    }
    # Fail-closed inside: a masker that fails withholds the value.
    masked, _findings, _errors = pipeline.mask_mapping(
        values, "replay_result.yaml", "replay-result", result.replay_of_run_id,
        keep=_is_own_value,
    )
    return replace(result, **masked)


def write_replay_result(
    result: ReplayResult, output_dir: Path, masking_pipeline: MaskingPipeline | None = None
) -> Path:
    from novafabric._capsule_fs import replace_capsule_file  # noqa: PLC0415
    from novafabric.capsule._manifest_write import check_export_target  # noqa: PLC0415
    from novafabric.capture.secrets import redact_identifiers  # noqa: PLC0415

    result = masked_by_maskers(result, masking_pipeline)
    check_export_target(output_dir / "replay_result.yaml")
    output_dir.mkdir(parents=True, exist_ok=True)
    path = output_dir / "replay_result.yaml"
    # File and tool names and error text come from the run, not from a scanned
    # capsule. Not the bare-hex rules: they would mask the file's own digests.
    text = yaml.dump(redact_identifiers(result.as_dict()), allow_unicode=True)
    # Replaced, never written through: a replayed command may have left a link here.
    replace_capsule_file(
        output_dir, path.name, text.encode("utf-8"), operation="nova replay"
    )
    return path


def masked_for_display(result: ReplayResult) -> ReplayResult:
    """*result* with the masking :func:`write_replay_result` applies to the file.

    What a terminal shows is what ``replay_result.yaml`` holds: names and error text
    come from the run, and a secret-shaped value in them is masked in both.
    """
    from novafabric.capture.secrets import redact_identifiers  # noqa: PLC0415

    shown = redact_identifiers({f.name: getattr(result, f.name) for f in fields(result)})
    return replace(result, **shown)
