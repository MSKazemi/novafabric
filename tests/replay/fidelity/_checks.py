"""Whether a retained fidelity record is evidence at all.

``_report`` aggregates; this module refuses. :func:`check_scenario` and :func:`check_control`
raise :class:`EvidenceError` for a record that is not well formed -- nothing is coerced or
defaulted. :func:`contradictions` lists where a well-formed record disagrees with itself or
with the engine's own report, and :func:`own_failure` what a control did not show.

Verdicts come from ``_harness.classify``: no classification rule lives here. These are
acceptance rules on top of it, so they can reject a record but never improve one.
"""

from __future__ import annotations

import json
import math
from types import SimpleNamespace
from typing import Any

from replay.fidelity._harness import (
    CANARY,
    SCENARIOS,
    VERDICTS,
    PhaseObservation,
    classify,
    e7_table,
    score_from_report_only,
)


class EvidenceError(Exception):
    """Raw evidence could not be collected, read safely or understood."""


KINDS = ("model", "tool", "network", "side_effects")
_NONE = type(None)
_OBSERVATION: dict[str, tuple[type, ...]] = {
    "started": (bool,),
    "finished": (bool,),
    "exit_code": (int, _NONE),
    "output_digest": (str, _NONE),
    "output": (dict, _NONE),
    "model_hits": (int,),
    "canary_in_output": (bool,),
    "tool_bodies": (int,),
    "connections": (int,),
    "outside_writes": (list,),
    "wall_s": (int, float),
}
_LIVE_COUNTERS = ("model_calls_live", "tool_calls_live", "network_connections_live")
_REPORT: dict[str, tuple[type, ...]] = {
    "status": (str,),
    "exit_code": (int, _NONE),
    "model_calls_mocked": (int, _NONE),
    "model_calls_recorded": (int, _NONE),
    "tool_calls_mocked": (int, _NONE),
    "child_processes_spawned": (int, _NONE),
    "fidelity_verdict": (str, _NONE),
    "divergences": (list,),
    **dict.fromkeys(_LIVE_COUNTERS, (int, _NONE)),
}


def loads_strict(text: str) -> Any:
    """``json.loads`` that refuses a repeated key (the last would win) and NaN/Infinity."""

    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for key, value in items:
            if key in out:
                raise EvidenceError(f"duplicate JSON key {key!r}")
            out[key] = value
        return out

    def constant(name: str) -> Any:
        raise EvidenceError(f"non-finite number {name}")

    return json.loads(text, object_pairs_hook=pairs, parse_constant=constant)


# ── shape ────────────────────────────────────────────────────────────────────


def _need(ok: bool, where: str, what: str) -> None:
    if not ok:
        raise EvidenceError(f"{where}: {what}")


def _typed(where: str, name: str, obj: Any, spec: dict[str, tuple[type, ...]]) -> None:
    _need(isinstance(obj, dict), where, f"{name} is not an object")
    for key, types in spec.items():
        # ``type(...) in``: a bool is not a count, and "false" is not False
        _need(key in obj and type(obj[key]) in types, where, f"{name}.{key} missing or mistyped")


def _check_run(where: str, run: Any) -> None:
    """The fields a scenario and a control share."""
    _need(isinstance(run, dict), where, "not an object")
    for name in ("capture", "replay"):
        obs = run.get(name)
        _typed(where, name, obs, _OBSERVATION)
        _need(set(obs) == set(_OBSERVATION), where, f"{name} holds unknown fields")
        for key in ("model_hits", "tool_bodies", "connections"):
            _need(obs[key] >= 0, where, f"{name}.{key} is negative")
        _need(
            all(isinstance(p, str) for p in obs["outside_writes"]),
            where,
            f"{name}.outside_writes is not a list of paths",
        )
        _need(
            math.isfinite(obs["wall_s"]) and obs["wall_s"] >= 0,
            where,
            f"{name}.wall_s is not a duration",
        )
    report = run.get("report")
    _typed(where, "report", report, _REPORT)
    _need(
        all(isinstance(k, (str, _NONE)) for k in report["divergences"]),
        where,
        "report.divergences is not a list of kinds",
    )
    _need(run.get("verdict") in VERDICTS, where, "verdict is missing or unknown")
    _need(type(run.get("outcome_equal")) is bool, where, "outcome_equal missing or mistyped")
    live = run.get("live")
    _need(
        isinstance(live, dict)
        and set(live) == set(KINDS)
        and all(type(n) is int for n in live.values()),
        where,
        "live does not count every oracle kind",
    )


def check_scenario(sid: str, summary: Any) -> None:
    _check_run(sid, summary)
    _need(summary.get("sid") == sid, sid, "sid does not match the record's key")
    expected = summary.get("expected")
    _need(
        isinstance(expected, list) and bool(expected) and all(v in VERDICTS for v in expected),
        sid,
        "expected holds no pre-registration",
    )
    ack = summary.get("acknowledged")
    _need(
        isinstance(ack, dict)
        and set(ack) == set(KINDS)
        and all(type(v) is bool for v in ack.values()),
        sid,
        "acknowledged does not answer every oracle kind",
    )
    _need(isinstance(summary.get("e7"), dict), sid, "e7 is not an object")


def check_control(name: str, record: Any) -> None:
    _check_run(name, record)
    _need(
        "replay_output_digest" in record,
        name,
        "replay_output_digest is missing",
    )
    if name.startswith("report-only:"):
        _need(record.get("report_only") in VERDICTS, name, "report_only is missing or unknown")


# ── self-consistency ─────────────────────────────────────────────────────────


def _against_faithful(
    cap: PhaseObservation,
    report: dict[str, Any],
    claims: tuple[str, ...],
    fidelity: str = "faithful",
) -> list[str]:
    """What the engine's own report must not say about a run the oracles call faithful.

    *fidelity* is ``not_compared`` for a ``not-compared`` run: all else is held to the same.
    """
    out: list[str] = []
    if cap.output_digest is None:
        out.append("faithful without a recorded output to reproduce")
    status = "success" if cap.exit_code == 0 else "failure"
    if report["exit_code"] != cap.exit_code or report["status"] != status:
        out.append("faithful, yet the report's outcome is not the recorded one")
    for key in _LIVE_COUNTERS:
        if report[key] != 0:
            out.append(f"faithful, yet {key} is {report[key]}")
    if report["fidelity_verdict"] != fidelity:
        out.append("faithful, against the report's fidelity verdict")
    if report["divergences"]:
        out.append("faithful, yet the report names divergences")
    if "model" in claims:
        served = report["model_calls_mocked"]
        if (
            served is None
            or served != report["model_calls_recorded"]
            or served != max(1, cap.model_hits)
        ):
            out.append("faithful, yet the model calls served do not cover the recorded ones")
    if "tool" in claims:
        served = report["tool_calls_mocked"]
        if served is None or served != max(1, cap.tool_bodies):
            out.append("faithful, yet the tool calls served do not cover the recorded ones")
    return out


def contradictions(run: dict[str, Any], claims: tuple[str, ...] | None) -> list[str]:
    """Where a well-formed scenario or control record disagrees with itself."""
    cap = PhaseObservation(**run["capture"])
    rep = PhaseObservation(**run["replay"])
    report, recorded = run["report"], run["verdict"]
    out: list[str] = []
    for phase, obs in (("capture", cap), ("replay", rep)):
        if obs.finished != (obs.exit_code is not None):
            out.append(f"{phase}: end marker and return code disagree")
        if obs.finished and not obs.started:
            out.append(f"{phase}: finished without a start marker")
        if not obs.started and obs.output_digest is not None:
            out.append(f"{phase}: output without a start marker")
        if obs.output_digest is None and (obs.output is not None or obs.canary_in_output):
            out.append(f"{phase}: output without its digest")
        if obs.output is not None and (CANARY in json.dumps(obs.output)) != obs.canary_in_output:
            out.append(f"{phase}: canary flag contradicts the output")
    if rep.output_digest == cap.output_digest and rep.output != cap.output:
        out.append("same digest, different outputs")
    if not (cap.started and cap.finished):
        out.append("capture did not start and finish")
    if cap.canary_in_output:
        out.append("canary in the capture output")
    verdict, equal, ack = classify(cap, rep, report, claims=claims)
    if recorded != verdict:
        out.append(f"recorded verdict {recorded!r}, the observations give {verdict!r}")
    derived: dict[str, Any] = {"outcome_equal": equal, "live": rep.live}
    if "acknowledged" in run:
        derived |= {"acknowledged": ack, "e7": e7_table(report, rep.live, ack)}
    for name, value in derived.items():
        if run[name] != value:
            out.append(f"stored {name} contradicts the observations")
    if recorded != "unmeasured":
        for kind in claims or ():
            if not cap.live[kind]:
                out.append(f"capture never saw the claimed {kind} activity")
    if recorded == "faithful":
        out += _against_faithful(cap, report, claims or ())
    if recorded == "not-compared":
        out += _against_faithful(cap, report, claims or (), "not_compared")
    if recorded in ("refused", "refused-mid-run"):
        # mid-run the engine may have served calls before it refused; before the start it
        # cannot have served any
        served = ("model_calls_mocked", "tool_calls_mocked") if recorded == "refused" else ()
        for key in (*served, *_LIVE_COUNTERS):
            if report[key] not in (0, None):
                out.append(f"{recorded}, yet {key} is {report[key]}")
    return out


# ── controls ─────────────────────────────────────────────────────────────────


def control_claims(name: str) -> tuple[str, ...] | None:
    """The oracle kinds of the workload a control perturbs; ``None`` for an unlisted one."""
    kind, _, arg = name.partition(":")
    if kind == "calls-nothing":
        return ()
    if kind == "report-only":
        return ("model",)  # S6b: the recording makes model calls; its file step is replay-only
    if kind in ("drop-response", "force-live", "mutated-output", "extra-live-call"):
        sid = arg or "S1"
    elif arg in SCENARIOS:
        sid = arg
    else:
        sid = {
            "tool-not-served": "S3",
            "changed-source": "S14",
            "drop-tool-record": "S15",
            "extra-live-tool": "S15",
            "structured-content": "S15",
            "tool-live": "S25",
            "facet-removed": "S25",
            "entry-changed": "S25",
            "second-run": "S25",
        }.get(kind, "")
    return SCENARIOS[sid].claims if sid in SCENARIOS else None


def _structured(obs: PhaseObservation) -> list[Any]:
    """``structuredContent`` of each MCP answer the workload wrote out."""
    answers = (obs.output or {}).get("mcp_stdio") or []
    return [a.get("structuredContent") for a in answers if isinstance(a, dict)]


def own_failure(name: str, record: dict[str, Any]) -> list[str]:
    """What the control had to show and did not: a verdict alone says nothing about why."""
    kind = name.partition(":")[0]
    cap = PhaseObservation(**record["capture"])
    rep = PhaseObservation(**record["replay"])
    report = record["report"]
    out: list[str] = []
    if kind == "drop-response":
        if record["verdict"] == "diverged" and not rep.started:
            out.append("diverged, yet the workload never started")
        if record["outcome_equal"]:
            out.append("reproduced the outcome")
        recorded = report["model_calls_recorded"]
        if (
            "model_queue_exhausted" not in report["divergences"]
            or recorded is None
            or recorded >= cap.model_hits
        ):
            out.append("no recorded response was missing")
    elif kind == "force-live":
        if not (rep.model_hits and rep.canary_in_output):
            out.append("no live model call with its canary")
    elif kind in ("facet-removed", "entry-changed"):
        if rep.started or report["status"] != "aborted":
            out.append("the replay was not aborted before the workload")
    elif kind == "second-run":
        if "adapter_run_count_mismatch" not in report["divergences"]:
            out.append("the second run was not reported")
        if any(record["live"].values()):
            out.append("the second run reached something live")
    elif kind in ("tool-not-served", "tool-live"):
        if not rep.tool_bodies:
            out.append("the tool body never ran")
    elif kind in ("mutated-output", "changed-source"):
        if not (
            rep.exit_code == cap.exit_code and rep.output_digest not in (None, cap.output_digest)
        ):
            out.append("did not finish as recorded with another output")
    elif kind == "calls-nothing":
        if any(cap.live.values()):
            out.append("the capture exercised something")
    elif kind == "extra-live-call":
        if (
            report["model_calls_mocked"] != cap.model_hits
            or report["model_calls_recorded"] != cap.model_hits
            or "model_calls_unconsumed" in report["divergences"]
        ):
            out.append("not every recorded call was served")
        if not record["outcome_equal"] or rep.canary_in_output:
            out.append("the recorded outcome was not reproduced")
    elif kind == "drop-tool-record":
        if not rep.started or record["outcome_equal"]:
            out.append("did not start and then fail to reproduce the outcome")
        if rep.tool_bodies:
            out.append("a tool call reached the server")
        if (
            "tool_call_unmatched" not in report["divergences"]
            or report["tool_calls_mocked"] != cap.tool_bodies - 1
        ):
            out.append("not exactly one recorded result was missing")
    elif kind == "extra-live-tool":
        if rep.tool_bodies or any(record["live"].values()):
            out.append("the extra call, or another, reached the server")
        if "tool_call_unmatched" not in report["divergences"]:
            out.append("the extra call was not refused as unmatched")
        if report["tool_calls_mocked"] != cap.tool_bodies:
            out.append("not every recorded call was served")
        if not rep.started or record["outcome_equal"]:
            out.append("did not start and then fail on the refused call")
    elif kind == "structured-content":
        recorded, replayed = _structured(cap), _structured(rep)
        if (
            not recorded
            or None in recorded
            or replayed != [None] * len(recorded)
            or rep.tool_bodies
            or record["outcome_equal"]
        ):
            out.append("structuredContent was not captured and then lost without a live call")
    elif kind == "report-only":
        alone = score_from_report_only(SimpleNamespace(report=report))  # type: ignore[arg-type]
        if record["report_only"] != alone:
            out.append("report_only is not what the report alone gives")
        if record["report_only"] == record["verdict"]:
            out.append("the report alone gives the same verdict")
        if not rep.outside_writes:
            out.append("no file side effect was observed")
        if cap.outside_writes:
            out.append("the recording itself wrote a file")
    return out
