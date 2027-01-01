from __future__ import annotations

import json
import logging
import os
import shlex
import subprocess
import tempfile
import textwrap
import time
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from importlib import resources
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

from novafabric import _bounded_yaml
from novafabric._capsule_fs import read_required_capsule_member
from novafabric._capsule_manifest import CapsuleManifestError
from novafabric._capture_gaps import call_record_gaps
from novafabric._oneline import printable, visible
from novafabric._paths import default_replays_dir
from novafabric._record_limit import check_record_count
from novafabric.audit import AuditEventType, AuditLog, resolve_audit_log_path
from novafabric.capsule._manifest_write import sealed_capsule_containing
from novafabric.capture._tool_codec import MUTATION_CLASSES, is_withheld_tool_record
from novafabric.capture._ulid import new_ulid
from novafabric.capture.process_invocation import ADAPTER_RUNS_ENV
from novafabric.capture.record_roles import logical_model_calls
from novafabric.mcp.exchanges import is_exchange_leg
from novafabric.policy import (
    PolicyDeniedError,
    PolicyInput,
    PolicyResource,
    PolicySubject,
    deployment_environment_from_capsule,
    get_policy_engine,
)
from novafabric.registry.runs_cache import run_id_of
from novafabric.replay._capsule_seal import SERVING_MODES, CapsuleSeal, read_capsule_seal
from novafabric.replay._child_observer import OBSERVE_ENV, ROLE_ENV, SITE_ENV
from novafabric.replay._contract import (
    MODEL_SURFACES,
    NO_COVERAGE,
    NestedCoverage,
    ReplayContractReport,
    describe_not_served,
    interceptable_tool_calls,
    is_servable_tool_record,
    model_queue_key,
    not_served_dry_run_lines,
    not_served_tool_calls,
    read_events,
    refused_surface,
    served_model_records,
    summarize,
    without_retried_interruptions,
)
from novafabric.replay._dispatcher import (
    CONTACTED_URLS_FILE,
    REFUSE_UNDECLARED_ENV,
    REPLAY_DISPATCHER_UNAVAILABLE_EXIT,
    TOOL_LADDER_ENV,
)
from novafabric.replay._echo_recovery import recover_tool_results_from_echo
from novafabric.replay._env_check import EnvironmentResolver, EnvWarning
from novafabric.replay._errors import (
    CapsuleNotReplayableError,
    CapsuleSealError,
    ModelSurfaceNotServableError,
    ReplayContentWithheldError,
    ReplayOverrideUnenforceableError,
    ReplayUndeclaredToolError,
    ReplayUnhookedLibraryError,
    ToolSurfaceNotServedError,
    UnknownReplayModeError,
)
from novafabric.replay._event_log_integrity import incomplete_divergence
from novafabric.replay._fidelity import (
    compute_fidelity,
    load_proof,
    recorded_file_signatures,
    unread_lines_note,
)
from novafabric.replay._fidelity import not_run as fidelity_not_run
from novafabric.replay._flags import REPLAY_MODES, ReplayFlags
from novafabric.replay._hermetic import (
    MECHANISM,
    ConnectTrace,
    HermeticSandbox,
    HermeticUnavailableError,
    LandlockSandbox,
    Sandbox,
    check_recorded_directory,
    check_writable,
    confine_reads,
    read_only_host_required,
    select_sandbox,
    server_env,
)
from novafabric.replay._launched_program import LaunchedProgram, launched_program_problem
from novafabric.replay._policy import (
    INSTALL_REQUIRED_ENV,
    LIVE_MODEL_CALLS_ENV,
    LIVE_MODEL_CALLS_REFUSE,
    SENDS_BLOCKED_ENV,
    TOOL_POLICY_ENV,
    PolicyEvaluator,
)
from novafabric.replay._reach import Reach
from novafabric.replay._recorded_pack import mark_recorded_pack, recorded_pack
from novafabric.replay._replay_capsule import (
    REPLAY_CAPSULE_FILE,
    write_mocked_replay_capsule,
)
from novafabric.replay._replayability import (
    ReexecutionPlan,
    not_reexecutable_reason,
    refusal_message,
    require_reexecution_plan,
)
from novafabric.replay._replayability_summary import calls_not_recorded
from novafabric.replay._request_compare import (
    REQUEST_CHANGES_ENV,
    REQUEST_CHANGES_FAIL,
    mark_rewritten,
    masked_sides,
)
from novafabric.replay._result import ReplayResult, masked_by_maskers, write_replay_result
from novafabric.replay._result_content import ResultContent, resolve_result_content
from novafabric.replay._semantic import compare_responses
from novafabric.replay._servability import (
    count_content_withheld,
    count_withheld_calls,
    covered_not_servable_records,
    describe_by_system,
    describe_live_count,
    endpoint_host,
    is_intercepted_unserved,
    not_servable_by_system,
    not_servable_records,
    refused_surfaces,
    system_of,
)
from novafabric.replay._substitution_delivery import undelivered_note
from novafabric.replay._unrecorded_model_call import UNRECORDED_MODEL_CALL
from novafabric.replay._workspace import (
    Workspace,
    WorkspaceError,
    copy_workspace,
    relocate_events,
)

_log = logging.getLogger(__name__)

#: Written as ``sitecustomize.py`` into the replayed process (ADR-0300). If the
#: replayed interpreter cannot even import novafabric (e.g. a different venv),
#: the failure is logged with the stdlib only, and a strict replay stops the
#: process before the workload runs instead of letting it call the network.
_MOCK_HOOK_LOADER = textwrap.dedent(f"""\
    import os as _os, sys as _sys, json as _json
    if _os.environ.get("NOVAFABRIC_REPLAY_QUEUE_PATH", ""):
        try:
            from novafabric.replay._dispatcher import install_from_env as _nf_install
        except Exception as _e:
            print(f"[novafabric] mock dispatcher install failed: {{_e}}", file=_sys.stderr)
            _events = _os.environ.get("NOVAFABRIC_REPLAY_EVENTS_PATH", "")
            _parts = _os.path.realpath(_events).split(_os.sep) if _events else []
            if any(_os.path.lexists(_os.sep.join(_parts[:_n] + [".seal"]))
                   for _n in range(2, len(_parts) + 1)):
                print("[novafabric] replay event log is in a sealed capsule; not written",
                      file=_sys.stderr)
                _events = ""
            if _events:
                try:
                    _line = (_json.dumps({{
                        "event": "install_failed", "pid": _os.getpid(),
                        "error": type(_e).__name__ + ": " + str(_e),
                    }}) + "\\n").encode("utf-8")
                    try:
                        _fh = open(_events, "a+b")
                    except PermissionError:
                        _fh = open(_events, "ab")
                    with _fh:
                        # A killed writer's partial line stays on a line of its own.
                        if _fh.readable() and _fh.seek(0, _os.SEEK_END):
                            _fh.seek(-1, _os.SEEK_END)
                            if _fh.read(1) != b"\\n":
                                _line = b"\\n" + _line
                        _fh.write(_line)
                except OSError:
                    pass
            if (_os.environ.get("NOVAFABRIC_REPLAY_DIVERGENCE_POLICY") != "warn"
                    or _os.environ.get("{INSTALL_REQUIRED_ENV}") == "1"
                    or _os.environ.get("{LIVE_MODEL_CALLS_ENV}") == "{LIVE_MODEL_CALLS_REFUSE}"):
                _os._exit({REPLAY_DISPATCHER_UNAVAILABLE_EXIT})
        else:
            _nf_install()
    elif _os.environ.get("{OBSERVE_ENV}", ""):
        # A child whose environment lost the dispatcher's variables (ADR-0319):
        # observe it with the stdlib-only bootstrap; serve nothing.
        try:
            import _nf_child_observer as _nf_obs
            _nf_obs.bootstrap_child(__file__)
        except Exception as _e:
            print(f"[novafabric] child process observer failed: {{_e}}", file=_sys.stderr)
""")

#: Name of the stdlib-only observer's copy in the replay site directory.
_CHILD_OBSERVER_MODULE = "_nf_child_observer"


#: Most distinct refused or sent model requests an intervention result describes.
MAX_LISTED_MODEL_CALL_MESSAGES = 20


def _account_live_calls(
    meta: dict[str, Any], events: list[dict[str, Any]]
) -> dict[str, Any] | None:
    """Record on an intervention what its re-run did about model calls and the network,
    and return the error of the first thing it refused. ``replay_observed`` is true only
    for a complete event log with the launched process's observers installed and every
    imported library hooked: otherwise a zero count says nothing. Under its ``warn``
    policy only a refusal is reported with policy ``fail``.

    The network facts are the ones a mocked replay reports (``summarize``), as yes/no:
    a served model call opens no connection, so one that was seen came from a tool or
    other code."""
    refused = [
        e for e in events if e.get("event") == "divergence" and e.get("policy") == "fail"
    ]
    unhooked = any(e.get("kind") == ReplayUnhookedLibraryError.kind for e in events)
    meta["model_calls_live"] = sum(e.get("event") == "model_live" for e in events)
    meta["model_calls_refused"] = sum(
        e.get("kind") != ReplayUnhookedLibraryError.kind for e in refused
    )
    network = summarize([], [], events, divergence_policy="warn", substitute_tools=False)
    meta["network_connection_observed"] = network.network_connections_live > 0
    if network.live_reach:
        meta["live_reach"] = network.live_reach
    meta["child_process_unobserved"] = (
        network.child_processes_unobserved > 0 or network.child_processes_capped
    )
    meta["replay_observed"] = (
        network.root_reported
        and incomplete_divergence(events) is None
        and not unhooked
    )
    reported = refused + [
        e for e in events
        if e.get("event") == "divergence" and e.get("kind") == UNRECORDED_MODEL_CALL
    ]
    meta["model_call_messages"] = list(
        dict.fromkeys(str(e.get("message", "")) for e in reported)
    )[:MAX_LISTED_MODEL_CALL_MESSAGES]
    if not refused:
        return None
    return {"type": "ReplayDivergence", "message": str(refused[0].get("message", ""))}


UNSERVED_SUBSTITUTION_NOTE = (
    "the substituted model-call record holds neither a reply nor an error replay can serve "
    "(clearing a failed call's error adds no reply), so the re-executed workload never saw "
    "the substitution; it is applied to the output capsule's streams and the checks only"
)


def _left_unserved(
    before: list[dict[str, Any]], after: list[dict[str, Any]], index: int
) -> bool:
    """The record at *index* held a replay queue position before the substitution and
    holds none after it, so the substitution never reaches the workload."""
    return any(r is before[index] for r in served_model_records(before)) and not any(
        r is after[index] for r in served_model_records(after)
    )


def _count_the_unserved_record(
    events: list[dict[str, Any]], surface: str
) -> list[dict[str, Any]]:
    """*events* with the substituted record counted in "capsule recorded N": the queue
    the re-run was given does not hold it, the capsule does."""
    out = []
    for event in events:
        count = event.get("recorded_queue_length")
        if event.get("surface") == surface and isinstance(count, int):
            message = str(event.get("message", "")).replace(
                f"(capsule recorded {count})",
                f"(capsule recorded {count + 1}, of which the substitution left one "
                "with nothing to serve)",
            )
            event = {**event, "message": message}
        out.append(event)
    return out


def write_replay_site(site_dir: Path) -> None:
    """Write the replayed interpreters' ``sitecustomize.py`` and the child
    observer it loads (``_child_observer``'s own source, stdlib only) into
    *site_dir*. Inert in a process without the replay's environment variables."""
    (site_dir / "sitecustomize.py").write_text(_MOCK_HOOK_LOADER)
    source = resources.files("novafabric.replay").joinpath("_child_observer.py").read_text(
        encoding="utf-8"
    )
    (site_dir / f"{_CHILD_OBSERVER_MODULE}.py").write_text(source, encoding="utf-8")

if TYPE_CHECKING:
    from novafabric.masking import MaskingPipeline

#: ``error.type`` of a replay refused because the project's maskers cannot be loaded.
MASKING_ERROR_TYPE = "MaskingPipelineError"


def _capsule_not_masked(result: ReplayResult) -> None:
    """The replay capsule was removed because it could not be masked: whatever the
    command did, the replay did not succeed and there is no capsule to name."""
    result.replay_capsule_ref = None
    if result.status != "aborted":
        result.status = "failure"
    result.error = {
        "type": MASKING_ERROR_TYPE,
        "message": "Masking pipeline error (fail-closed): the replay capsule could not "
        "be scanned and masked, and was removed",
    }

#: How long a mocked/intervention replay subprocess may run before it is killed.
#: Named because the timeout is now reported as a distinct outcome rather than
#: being flattened into an exit code.
REPLAY_SUBPROCESS_TIMEOUT_S = 600



def _source_run_id(manifest: dict[str, Any], capsule_dir: Path) -> str:
    """The run a replay is of. A null or empty ``run_id`` is named by its directory."""
    if "run_id" not in manifest:
        return "unknown"
    return run_id_of(manifest, capsule_dir.resolve().name)


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _invocation_report(plan: ReexecutionPlan) -> str:
    """What a re-executing replay will run, when it is not ``capsule.yaml:command``
    (ADR-0306 Q7, owner decision O6: shown in the dry run, never prompted)."""
    if plan.source != "process_invocation":
        return ""
    return (
        "Command (the recorded process invocation of an adapter capsule, ADR-0306 Q7):\n"
        f"  {visible(shlex.join(plan.command))}\n"
        f"  cwd: {visible(plan.cwd)}\n"
        "  stdin: closed (/dev/null)\n\n"
    )


def _write_dry_run_report(result_dir: Path, text: str) -> None:
    """Write the dry-run report as UTF-8, which its readers expect, whatever the locale.

    A recorded tool name can hold a lone surrogate, which UTF-8 cannot; it is escaped.
    """
    # Each line escapes its own capsule values; this is for one that does not.
    (result_dir / "dry_run_report.txt").write_text(
        printable(text), encoding="utf-8", errors="backslashreplace"
    )


def _why_unserved(record: Any) -> str:
    """The dry-run line's reason, when the dispatcher refuses the call's method."""
    surface = refused_surface(record)
    return f" -- {surface} is not served by mocked replay" if surface else ""


def _unserved_label(record: Any, records: list[Any]) -> str:
    """What the dry run says an unservable model call would do: ``LIVE`` unless
    replay is sure to answer it without the network."""
    if is_intercepted_unserved(record, records):
        return "intercepted, not served (no network)"
    return "LIVE"


def _read_jsonl(
    path: Path, unreadable: dict[str, int] | None = None
) -> list[dict[str, Any]]:
    # Absent = no recorded calls. Present but unusable (a link, FIFO, directory)
    # raises CapsuleRequiredFileError: a replay never runs on a partial record.
    records = []
    text = read_required_capsule_member(path, operation="nova replay")
    if text is not None:
        # Only a newline ends a record: a JSON string may carry U+2028 or U+0085
        # unescaped, and ``str.splitlines`` cut the record there.
        lines = text.split("\n")
        check_record_count(lines, path)
        skipped: list[int] = []
        for number, line in enumerate(lines, start=1):
            line = line.strip()
            if line:
                try:
                    records.append(json.loads(line))
                except (ValueError, RecursionError):
                    skipped.append(number)
        if skipped:
            if unreadable is not None:
                unreadable[path.name] = len(skipped)
            _log.warning(
                "%s: skipped %d line(s) that are not a JSON record (first: line %d); "
                "they are not part of this replay",
                path, len(skipped), skipped[0],
            )
    return records


def _mark_rewritten_calls(
    capsule_dir: Path, model_calls: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """*model_calls* for the replayed process, marked where a masker rewrote them
    at capture, so their requests are not compared (issue #697)."""
    proof = load_proof(capsule_dir)
    if proof is None:
        return model_calls
    text = read_required_capsule_member(
        capsule_dir / "model-calls.jsonl", operation="nova replay"
    )
    return mark_rewritten(model_calls, masked_sides(text or "", proof))


def _withheld_refusal(
    model_records: list[Any], tool_calls: list[dict[str, Any]],
    coverage: NestedCoverage = NO_COVERAGE,
) -> ReplayContentWithheldError | None:
    """Why a replay of this capsule cannot start, or ``None`` (every capsule whose
    content was stored).

    *tool_calls* are the ones the mode would have to answer. A call *coverage*
    covers is never made, so it refuses nothing."""
    models = count_withheld_calls(model_records, coverage)
    tools = sum(
        1 for r in tool_calls
        if is_withheld_tool_record(r) and not coverage.is_covered(r)
    )
    return ReplayContentWithheldError(models, tools) if models or tools else None


def _servable_tool_count(tool_calls: list[dict[str, Any]]) -> int:
    """ADR-0300: `tool_calls_available` = recorded calls a tool dispatcher can
    serve (MCP, and servable `record.tool` records -- ADR-0306);
    `tool_calls_recorded` carries the full count beside it."""
    return sum(1 for r in interceptable_tool_calls(tool_calls) if is_servable_tool_record(r))


def _contract_fields(report: ReplayContractReport) -> dict[str, Any]:
    """The ADR-0300 counters a mocked replay result carries."""
    return {
        "model_calls_mocked": report.model_calls_mocked,
        "model_calls_available": report.model_calls_available,
        "model_calls_unmatched": report.model_calls_unmatched,
        "model_calls_not_servable": report.model_calls_not_servable,
        "tool_calls_mocked": report.tool_calls_mocked,
        "tool_calls_available": report.tool_calls_available,
        "tool_calls_recorded": report.tool_calls_recorded,
        "tool_calls_live": report.tool_calls_live,
        "tool_calls_unmatched": report.tool_calls_unmatched,
        "queues_fully_consumed": report.queues_fully_consumed,
        "divergence_reason": report.divergence_reason,
        "replay_contract": report.as_dict(),
    }


def _load_capsule(capsule_dir: Path) -> dict[str, Any]:
    # Present but unusable (a link, FIFO, directory) raises CapsuleRequiredFileError.
    text = read_required_capsule_member(capsule_dir / "capsule.yaml", operation="nova replay")
    if text is None:
        raise ValueError(f"capsule.yaml not found in {capsule_dir}")
    try:
        manifest = _bounded_yaml.safe_load(text)
    except _bounded_yaml.YamlLimitError:
        raise
    except (yaml.YAMLError, ValueError, RecursionError) as exc:
        mark = getattr(exc, "problem_mark", None)
        where = f" at line {mark.line + 1}, column {mark.column + 1}" if mark else ""
        raise CapsuleManifestError(
            f"{capsule_dir / 'capsule.yaml'}: not valid YAML{where}", rel="capsule.yaml"
        ) from exc
    # An empty mapping names no run: replaying it would report success over nothing.
    if not isinstance(manifest, dict) or not manifest:
        raise CapsuleManifestError(
            f"{capsule_dir / 'capsule.yaml'}: not a non-empty mapping", rel="capsule.yaml"
        )
    return manifest


def _load_replay_policy(capsule_dir: Path) -> dict[str, Any]:
    # A replay policy that is present but unusable is an error, never the default.
    text = read_required_capsule_member(capsule_dir / "replay.yaml", operation="nova replay")
    if text is None:
        return {"schema_version": "0.1.0"}
    return _bounded_yaml.safe_load(text) or {}


def _load_env_lock(capsule_dir: Path) -> Any:
    """The parsed ``env.lock``, whatever its shape; ``{}`` when absent or empty.

    Text that is not YAML is returned as is, so the environment check reports it
    as not a mapping instead of the replay ending in a traceback.
    """
    text = read_required_capsule_member(capsule_dir / "env.lock", operation="nova replay")
    if text is None:
        return {}
    try:
        value = _bounded_yaml.safe_load(text)
    except _bounded_yaml.YamlLimitError:
        raise
    except (yaml.YAMLError, ValueError):
        return text
    return {} if value is None else value


#: What the lines that could not be read are missing from, per mode that has neither a
#: fidelity verdict (mocked) nor an eligibility verdict (exact) to say it in.
_UNREAD_LINES_LIMIT = {
    "forensic": " and from these counts",
    "semantic": "; a similarity score covers only the responses that could be read",
    "intervention": ", from its checks and from its output capsule",
}


def _unread_line_warnings(mode: str, unreadable: dict[str, int]) -> list[EnvWarning]:
    """One ``env_warnings`` entry per call stream with lines *mode* left out."""
    limit = _UNREAD_LINES_LIMIT.get(mode)
    if limit is None:
        return []
    return [
        EnvWarning(
            field=name,
            recorded=f"{count} unreadable line{'' if count == 1 else 's'}",
            current="",
            severity="major",
            message=unread_lines_note({name: count}) + limit,
        )
        for name, count in unreadable.items()
    ]


# The modes that answer from the recorded calls. They report a gap and do not refuse:
# what was recorded can still be inspected and served.
_CALL_GAP_LIMIT: dict[str, str] = {
    "forensic": "this inspection covers only the calls the capsule holds",
    "mocked": "a call that was not captured has no recorded response here",
}


def _call_gap_warnings(mode: str, manifest: dict[str, Any]) -> list[EnvWarning]:
    """One ``env_warnings`` entry when the capsule says calls may not have been captured."""
    limit = _CALL_GAP_LIMIT.get(mode)
    gaps = call_record_gaps(manifest)
    if limit is None or not gaps:
        return []
    said = ", ".join(f"{key}: {word}" for key, word in sorted(gaps.items()))
    return [
        EnvWarning(
            field="capture_gaps",
            recorded=said,
            current="",
            severity="major",
            message=f"the capsule says calls may be missing ({said}); {limit}",
        )
    ]


def exact_findings(
    env_lock: dict[str, Any],
    model_calls: list[dict[str, Any]],
    schema_drift: list[dict[str, Any]] | None,
    manifest: dict[str, Any] | None,
    *,
    drift_unchecked: bool = False,
    unreadable: Mapping[str, int] | None = None,
    not_recorded: Mapping[str, int] | None = None,
) -> list[tuple[str, str]]:
    """Why a capsule is not eligible for ``--mode exact``, as ``(code, message)``.

    Empty when it is. Pure, so a caller that must not write a replay result (the
    MCP ``replay_support`` tool) applies the same rules as the engine. *unreadable*
    is the number of lines per call stream that could not be read, *not_recorded*
    what :func:`~novafabric.replay._replayability_summary.calls_not_recorded` found.
    """
    findings: list[tuple[str, str]] = []
    # A byte-exact re-run needs something to re-run.
    not_reexecuted = None if manifest is None else not_reexecutable_reason(manifest)
    if not_reexecuted is not None:
        findings.append((
            "no_reexecutable_command",
            f"{not_reexecuted} — exact replay needs a re-runnable command",
        ))
    # "mode" is the canonical field name (environment.schema.json).
    # Old capsules (pre-v0.2) may omit it; treat as "best-effort".
    env_mode = env_lock.get("mode") or env_lock.get("lock_mode") or "best-effort"
    if env_mode != "deterministic":
        findings.append((
            "env_lock_not_deterministic",
            f"env.lock mode is '{env_mode}' — exact replay requires mode=deterministic",
        ))
    for mc in model_calls:
        # Records use flat OTel-GenAI keys; the seed is gen_ai.request.seed.
        if mc.get("gen_ai.request.seed") in (None, ""):
            findings.append((
                "model_call_without_seed",
                f"model_call {str(mc.get('model_call_id') or '?')[:10]} has no seed — "
                "exact reproduction of remote LLM responses is not guaranteed",
            ))
            break  # one warning is enough to flag the issue
    # ADR-0128: a stored tool result that no longer conforms to its
    # declared schema is a hard refusal in exact mode (fail-closed).
    for finding in schema_drift or []:
        tool_call_id = str(finding.get("tool_call_id") or "?")
        findings.append((
            "schema_drift",
            f"tool_call {tool_call_id[:10]} does not conform to its declared "
            "schema_ref — schema drift blocks exact replay (ADR-0128)",
        ))
    # Fail closed: a declared schema nobody evaluated is not "no drift".
    if drift_unchecked:
        findings.append((
            "schema_drift_not_checked",
            "tool schema drift was not checked: a declared schema was not evaluated",
        ))
    # A run whose calls could not all be recorded may hold none to find fault with.
    gaps = {} if manifest is None else call_record_gaps(manifest)
    if gaps:
        named = ", ".join(f"{key}: {word}" for key, word in sorted(gaps.items()))
        findings.append((
            "calls_not_captured",
            f"the capsule says calls may be missing ({named}) — "
            "exact replay needs every recorded call",
        ))
    # Capture itself counts the calls it saw and could not write down.
    if not_recorded:
        counted = ", ".join(f"{name}: {count}" for name, count in sorted(not_recorded.items()))
        findings.append((
            "calls_not_captured",
            f"capture-health.json does not show that every call was recorded ({counted}) — "
            "exact replay needs every recorded call",
        ))
    # The same for a line nobody could read: it may be a call with no seed.
    if unreadable:
        findings.append((
            "call_lines_not_read",
            f"{unread_lines_note(unreadable)} — exact replay needs every recorded call",
        ))
    return findings


class ReplayEngine:
    """Replay or inspect one capsule: the engine behind ``nova replay``.

    Args:
        capsule_dir: The capsule to replay.
        flags: Mode and safety settings (:class:`ReplayFlags`).
        base_dir: Where replay output goes; defaults to
            ``$NOVAFABRIC_HOME/replays`` (``default_replays_dir()``).
        actor: The identity the ``replay_mutating`` policy gate evaluates and the
            audit log records.
        work_dir: The directory the replayed command runs in and, under
            ``--hermetic``, may write, instead of this process's working directory
            or a capsule's recorded one. A service passes a new empty directory per
            replay, so that nothing else it holds is writable; the command then gets
            that directory as ``HOME`` and a fixed list of this process's variables,
            not its whole environment.
        evaluate_regex_schemas: Whether drift re-validation (ADR-0128) evaluates
            schemas with a regex keyword. A server passes ``False``: the capsule
            supplies the expression, and matching it in the server process has no
            time limit. The result then says ``schema_drift_check: not_checked``.
            Every other capsule schema is evaluated in a time-bounded child
            process, and a check that does not finish says the same.
    """

    #: Set by ``work_dir``; a class default for callers that bypass ``__init__``.
    _work_dir: Path | None = None
    _evaluate_regex_schemas: bool = True
    #: ``"not_checked"`` when a tool schema was left unevaluated.
    _schema_drift_check: str | None = None
    #: The project's maskers for what this run writes (ADR-0135); same reason.
    _masking: MaskingPipeline | None = None

    def __init__(
        self,
        capsule_dir: Path,
        flags: ReplayFlags,
        base_dir: Path | None = None,
        actor: str = "cli",
        work_dir: Path | None = None,
        protected_paths: Sequence[Path] = (),
        evaluate_regex_schemas: bool = True,
    ) -> None:
        self._evaluate_regex_schemas = evaluate_regex_schemas
        self._work_dir = work_dir
        #: Files of the caller's own that a confined replay must not be able to read.
        self._protected_paths = tuple(protected_paths)
        self._capsule_dir = capsule_dir
        self._flags = flags
        self._base_dir = base_dir or default_replays_dir()
        self._actor = actor
        #: ADR-0332 verdict on the source capsule's seal, set by :meth:`run`.
        self._source_seal: dict[str, Any] | None = None
        #: What the result keeps of compared values, set by :meth:`_run_mode`.
        self._content = ResultContent(keep=False)

    def run(self) -> ReplayResult:
        """Replay the capsule according to the flags; write ``replay_result.yaml``.

        A replay that diverges or is refused is reported in the returned result
        (``status`` ``failure`` or ``aborted``, with ``divergence_reason`` or
        ``error``), not raised.

        Raises:
            UnknownReplayModeError: ``flags.mode`` is not a replay mode.
            ValueError: the capsule has no ``capsule.yaml``.
            CapsuleManifestError: ``capsule.yaml`` is not a non-empty YAML mapping.
            ReplayEnvironmentMismatchError: ``flags.required_environment`` is set
                and the capsule recorded another deployment environment, or none.
            PolicyDeniedError: a write-permitting flag is set and the
                ``replay_mutating`` policy gate denied *actor*.
        """
        if self._flags.mode not in REPLAY_MODES:
            raise UnknownReplayModeError(self._flags.mode)
        manifest = _load_capsule(self._capsule_dir)
        # ADR-0126 opt-in gate: refuse before anything runs (no policy call,
        # no replay directory) unless the capsule recorded the environment.
        if self._flags.required_environment is not None:
            from novafabric.replay.environment_gate import check_replay_environment

            check_replay_environment(self._capsule_dir, self._flags.required_environment)
        # ADR-0332: the seal is read before any recorded stream is.
        # A mode that serves refuses a broken seal; the others report it.
        serving = self._flags.mode in SERVING_MODES
        seal = read_capsule_seal(self._capsule_dir, serving=serving)
        if seal.state == "invalid" and serving:
            return self._refuse_seal(manifest, seal)
        self._source_seal = seal.as_dict()
        self._masking = None
        result = self._run_mode(manifest)
        result.capsule_seal = seal.as_dict()
        result.schema_drift_check = self._schema_drift_check
        # A replay capsule's result is written once, before its seal: writing it
        # again here would change a sealed file.
        if result.replay_capsule_ref is None:
            write_replay_result(result, self._base_dir / result.replay_id, self._masking)
        # What the caller shows or stores is what the file holds.
        return masked_by_maskers(result, self._masking)

    def _refuse_seal(self, manifest: dict[str, Any], seal: CapsuleSeal) -> ReplayResult:
        refusal = CapsuleSealError(self._capsule_dir, str(seal.reason), seal.detail)
        replay_id = new_ulid()
        result_dir = self._base_dir / replay_id
        now = _now()
        dry_run = self._flags.dry_run
        result = ReplayResult(
            replay_id=replay_id,
            replay_of_run_id=_source_run_id(manifest, self._capsule_dir),
            mode=self._flags.mode,
            status="dry_run" if dry_run else "aborted",
            start_time=now,
            end_time=now,
            duration_ms=0,
            policy_flags_used=self._flags.active_flag_names(),
            env_warnings=[],
            error=refusal.as_error(),
            fidelity=(
                fidelity_not_run("the replay was refused before the command ran").as_dict()
                if self._flags.mode == "mocked" and not dry_run else None
            ),
            capsule_seal=seal.as_dict(),
        )
        result_dir.mkdir(parents=True, exist_ok=True)
        if dry_run:
            _write_dry_run_report(result_dir, f"REFUSED: {visible(refusal)}\n")
        write_replay_result(result, result_dir)
        return result

    def _run_mode(self, manifest: dict[str, Any]) -> ReplayResult:
        replay_policy = _load_replay_policy(self._capsule_dir)
        # The environment check gets the raw value so a damaged lock is reported;
        # everything else reads keys and gets a mapping.
        recorded_env_lock = _load_env_lock(self._capsule_dir)
        env_lock = recorded_env_lock if isinstance(recorded_env_lock, dict) else {}
        # ADR-0305: replay sees logical calls only -- the wire hook's transport
        # records are neither served nor counted (model_calls_recorded).
        # ADR-0319 classifies servability over the whole stream: a record's
        # role depends on the records around it.
        unreadable: dict[str, int] = {}
        recorded_model_records = _read_jsonl(
            self._capsule_dir / "model-calls.jsonl", unreadable
        )
        model_calls = logical_model_calls(recorded_model_records)
        # MCP input-request exchange records share the stream; they are not calls.
        tool_records = _read_jsonl(self._capsule_dir / "tool-calls.jsonl", unreadable)
        tool_calls = [
            r for r in tool_records if isinstance(r, dict) and not is_exchange_leg(r)
        ]
        # A JSON line that is not an object is no tool call.
        if not_objects := sum(1 for r in tool_records if not isinstance(r, dict)):
            unreadable["tool-calls.jsonl"] = (
                unreadable.get("tool-calls.jsonl", 0) + not_objects
            )
        if self._flags.mode != "mocked":
            # Nor is one a model call. Mocked keeps it: it refuses to serve the record.
            objects = [r for r in model_calls if isinstance(r, dict)]
            if len(objects) != len(model_calls):
                unreadable["model-calls.jsonl"] = (
                    unreadable.get("model-calls.jsonl", 0) + len(model_calls) - len(objects)
                )
                model_calls = objects
        if self._flags.mode == "mocked":
            # ADR-0306 r3: a payloads-off tool result the next recorded model
            # request echoes under exactly the recorded digest is servable.
            # Digests are compared under the secret rules they were taken with.
            self._recorded_pack = recorded_pack(load_proof(self._capsule_dir))
            tool_calls = without_retried_interruptions(recover_tool_results_from_echo(
                tool_calls, recorded_model_records, pack=self._recorded_pack
            ))

        env_warnings = EnvironmentResolver().check(recorded_env_lock)
        run_id = _source_run_id(manifest, self._capsule_dir)
        evaluator = PolicyEvaluator(replay_policy, self._flags)
        # ADR-0306 r3c: a call made inside a tool call that is certain to be
        # served is never made, so it refuses nothing up front (mocked only).
        coverage = evaluator.coverage(tool_calls)
        not_servable = not_servable_by_system(recorded_model_records, coverage)
        refused_sdk = refused_surfaces(recorded_model_records, coverage)

        # ADR-0128: re-validate stored tool calls against their *current*
        # declared schemas. Drift is recorded on the replay result in every
        # mode; only `exact` gates on it (hard refusal via exact_reasons).
        from novafabric.capture.schema_validation import revalidate_tool_calls

        # The result states the values it compared only where the capture level
        # stores payloads; fixed once, before anything runs.
        self._content = resolve_result_content()
        unchecked: list[str] = []
        schema_drift = self._content.schema_drift(
            revalidate_tool_calls(
                tool_calls, self._capsule_dir,
                skip_regex=not self._evaluate_regex_schemas, not_checked=unchecked,
            )
        )
        self._schema_drift_check = "not_checked" if unchecked else None

        # Policy gate — for every replay a write-permitting ladder flag is set on
        # (--allow-mutating, --allow-external-side-effects, --allow-unknown-mutation;
        # ReplayFlags.permits_writes is the one source of truth). Read-only
        # replays are never blocked. A policy engine error propagates: refused.
        if self._flags.permits_writes:
            engine = get_policy_engine()
            inp = PolicyInput(
                action="replay_mutating",
                subject=PolicySubject(user=self._actor),
                resource=PolicyResource(
                    kind="capsule",
                    ref=run_id,
                    # ADR-0126: recorded value verbatim; null when absent.
                    deployment_environment=deployment_environment_from_capsule(
                        self._capsule_dir
                    ),
                ),
            )
            decision = engine.evaluate(inp)
            AuditLog(resolve_audit_log_path()).append(
                event_type=(
                    AuditEventType.POLICY_ALLOW
                    if decision.allow
                    else AuditEventType.POLICY_DENY
                ),
                actor=self._actor,
                resource_id=run_id,
                details={
                    "decision_id": decision.decision_id,
                    "reason": decision.reason,
                    "action": "replay_mutating",
                },
            )
            if not decision.allow:
                raise PolicyDeniedError(decision.reason, decision.decision_id)

        # Before the dry run, which must say it too.
        env_warnings += _call_gap_warnings(self._flags.mode, manifest)

        if self._flags.dry_run:
            return self._dry_run(
                run_id, manifest, evaluator, tool_calls, env_warnings, unreadable=unreadable,
                recorded_model_records=recorded_model_records,
                not_servable=not_servable,
            )

        env_warnings += _unread_line_warnings(self._flags.mode, unreadable)

        if self._flags.mode == "forensic":
            return self._forensic(
                run_id, manifest, model_calls, tool_calls, env_warnings, schema_drift
            )

        if self._flags.mode == "semantic":
            return self._semantic(run_id, model_calls, env_warnings, schema_drift)

        if self._flags.mode == "exact":
            return self._exact(
                run_id, env_lock, model_calls, env_warnings, schema_drift,
                manifest=manifest, unreadable=unreadable,
            )

        # The two modes that run the command and write a capsule. Resolved before
        # either does anything, as `nova capture` resolves it (ADR-0135).
        refused = self._load_maskers(run_id, env_warnings)
        if refused is not None:
            return refused

        if self._flags.mode == "intervention":
            return self._intervention(
                manifest, run_id, model_calls, tool_calls, env_warnings,
                evaluator,
                recorded_model_records=recorded_model_records,
            )

        return self._mocked(
            manifest,
            run_id,
            model_calls,
            tool_calls,
            evaluator,
            env_warnings,
            schema_drift,
            not_servable=not_servable,
            refused_sdk=refused_sdk,
            content_withheld=count_content_withheld(recorded_model_records, coverage),
            withheld=_withheld_refusal(
                recorded_model_records, interceptable_tool_calls(tool_calls), coverage
            ),
            unreadable=unreadable,
        )

    def _load_maskers(self, run_id: str, env_warnings: list[Any]) -> ReplayResult | None:
        """Load the project's maskers; the refusal to return when they cannot be."""
        from novafabric.masking import (
            MaskerRegistrationError,
            MaskingConfigError,
            load_project_pipeline,
        )

        try:
            # The capsule is received data: its own config and modules are never
            # loaded, also when the replay is run from inside it.
            self._masking = load_project_pipeline(untrusted_root=self._capsule_dir)
        except (MaskingConfigError, MaskerRegistrationError) as exc:
            now = _now()
            return ReplayResult(
                replay_id=new_ulid(),
                replay_of_run_id=run_id,
                mode=self._flags.mode,
                status="aborted",
                start_time=now,
                end_time=now,
                duration_ms=0,
                policy_flags_used=self._flags.active_flag_names(),
                env_warnings=[w.as_dict() for w in env_warnings],
                error={
                    "type": MASKING_ERROR_TYPE,
                    "message": f"Masking pipeline error (fail-closed): {exc}",
                },
                fidelity=(
                    fidelity_not_run("the replay was refused before the command ran").as_dict()
                    if self._flags.mode == "mocked" else None
                ),
            )
        return None

    def _intervention(
        self,
        manifest: dict[str, Any],
        run_id: str,
        model_calls: list[dict[str, Any]],
        tool_calls: list[dict[str, Any]],
        env_warnings: list[Any],
        evaluator: PolicyEvaluator,
        *,
        recorded_model_records: list[Any] | None = None,
    ) -> ReplayResult:
        """Counterfactual replay (ADR-0086, experimental).

        Source capsule is read-only; substitution applied to deep copies;
        downstream steps re-execute under mocked semantics; output is a
        minimal capsule hard-marked ``replay_mode: intervention``.
        """
        from novafabric.replay._intervention import (
            apply_intervention,
            load_intervention_spec,
            run_checks,
            write_intervention_capsule,
        )

        start = _now()
        t0 = time.monotonic()
        replay_id = new_ulid()
        result_dir = self._base_dir / replay_id

        # Before the spec or a check reads anything: its output is a capsule of
        # the recorded streams, and there is no content to substitute or to check.
        withheld = _withheld_refusal(recorded_model_records or [], tool_calls)
        if withheld is not None:
            refused = ReplayResult(
                replay_id=replay_id,
                replay_of_run_id=run_id,
                mode="intervention",
                status="aborted",
                start_time=start,
                end_time=_now(),
                duration_ms=int((time.monotonic() - t0) * 1000),
                policy_flags_used=self._flags.active_flag_names(),
                env_warnings=[w.as_dict() for w in env_warnings],
                model_calls_not_servable=withheld.model_calls,
                tool_calls_recorded=len(tool_calls),
                error=withheld.as_error(),
                fidelity=fidelity_not_run(
                    "the replay was refused before the command ran"
                ).as_dict(),
            )
            write_replay_result(refused, result_dir, self._masking)
            return refused

        # No tool is intercepted here, so an allow=false cannot be held: a strict
        # replay runs nothing, as `mocked` does for a transport it cannot intercept.
        not_reexecuted = not_reexecutable_reason(manifest)
        if not_reexecuted is None and evaluator.has_deny_override():
            not_enforced = ReplayOverrideUnenforceableError(
                evaluator.unheld_denies(tool_calls), intervention=True
            )
            if evaluator.intervention_refuses():
                refused = ReplayResult(
                    replay_id=replay_id,
                    replay_of_run_id=run_id,
                    mode="intervention",
                    status="aborted",
                    start_time=start,
                    end_time=_now(),
                    duration_ms=int((time.monotonic() - t0) * 1000),
                    policy_flags_used=self._flags.active_flag_names(),
                    env_warnings=[w.as_dict() for w in env_warnings],
                    tool_calls_recorded=len(tool_calls),
                    error=not_enforced.as_error(),
                )
                write_replay_result(refused, result_dir, self._masking)
                return refused
            env_warnings = [*env_warnings, EnvWarning(
                field="replay.yaml",
                recorded="allow: false",
                current="",
                severity="major",
                message=f"{not_enforced.kind} (--permissive): {not_enforced}",
            )]

        spec = load_intervention_spec(self._flags.intervention_file)
        mutated_model_calls, mutated_tool_calls, matched_index = apply_intervention(
            spec, model_calls, tool_calls
        )
        check_outcomes = run_checks(
            spec.checks, mutated_model_calls, mutated_tool_calls, self._content
        )
        fatal_failures = [
            o.name
            for o, c in zip(check_outcomes, spec.checks)
            if not o.passed and c.fatal
        ]

        intervention_meta: dict[str, Any] = {
            **spec.describe(),
            "matched_event_index": matched_index,
            "checks": [o.model_dump(exclude_none=True) for o in check_outcomes],
        }

        if fatal_failures:
            result = ReplayResult(
                replay_id=replay_id,
                replay_of_run_id=run_id,
                mode="intervention",
                status="aborted",
                start_time=start,
                end_time=_now(),
                duration_ms=int((time.monotonic() - t0) * 1000),
                policy_flags_used=self._flags.active_flag_names(),
                env_warnings=[w.as_dict() for w in env_warnings],
                intervention=intervention_meta,
                error={
                    "type": "FatalCheckFailed",
                    "message": (
                        "fatal check(s) failed: " + ", ".join(fatal_failures)
                    ),
                },
            )
            write_replay_result(result, result_dir, self._masking)
            return result

        exit_code: int | None = None
        refusal: dict[str, Any] | None = None
        unserved = spec.target.stream == "model-calls" and _left_unserved(
            model_calls, mutated_model_calls, matched_index
        )
        if not_reexecuted is None:
            plan = require_reexecution_plan(manifest, "intervention")
            exit_code, run_error = self._run_mocked_subprocess(
                plan.command, mutated_model_calls, plan=plan
            )
            status = "success" if exit_code == 0 else "failure"
            events = self._replay_events
            if unserved:
                queue = str(model_queue_key(model_calls[matched_index]))
                events = _count_the_unserved_record(events, MODEL_SURFACES[queue])
            refusal = _account_live_calls(intervention_meta, events)
            if refusal is not None:  # even if the workload caught it and exited 0
                status, run_error = "failure", refusal
        else:
            # No re-executable command (an empty command, an otel-import or a
            # framework-adapter `@framework:name` label): never spawn it --
            # emit the mutated streams only, and say so on the result.
            status = "success"
            run_error = None
        intervention_meta["downstream_reexecuted"] = not_reexecuted is None
        if not_reexecuted is not None:
            intervention_meta["downstream_not_reexecuted_reason"] = not_reexecuted

        # Only the model-calls stream feeds the re-executed workload (through the
        # mocked queue). Intervention installs no tool dispatcher (ADR-0300), so a
        # tool-calls substitution changes the output capsule and the checks, never
        # what the workload saw — say so rather than imply the effect was measured.
        reexecuted = not_reexecuted is None
        unseen = (
            undelivered_note(
                model_calls, mutated_model_calls, matched_index, self._replay_events
            )
            if reexecuted and spec.target.stream == "model-calls" and not unserved
            else None
        )
        delivered = (
            reexecuted and spec.target.stream == "model-calls"
            and not unserved and unseen is None
        )
        intervention_meta["substitution_delivered_to_workload"] = delivered
        if not delivered:
            intervention_meta["substitution_note"] = (
                f"no command was re-executed ({not_reexecuted}); the substitution "
                "is applied to the output capsule's streams and the checks only"
                if not reexecuted
                else UNSERVED_SUBSTITUTION_NOTE
                if unserved
                else unseen
                if unseen is not None
                else "the re-executed workload's tools ran live and never saw the "
                "substituted tool-call record; it is applied to the output "
                "capsule's streams and the checks only (ADR-0300, ADR-0306)"
            )

        result = ReplayResult(
            replay_id=replay_id,
            replay_of_run_id=run_id,
            mode="intervention",
            status=status,
            start_time=start,
            end_time=_now(),
            duration_ms=int((time.monotonic() - t0) * 1000),
            policy_flags_used=self._flags.active_flag_names(),
            env_warnings=[w.as_dict() for w in env_warnings],
            model_calls_mocked=len(mutated_model_calls),
            # ADR-0300: intervention installs no tool dispatcher (a
            # counterfactual's tools run live), so nothing is substituted.
            tool_calls_mocked=0,
            tool_calls_available=_servable_tool_count(mutated_tool_calls),
            tool_calls_recorded=len(mutated_tool_calls),
            exit_code=exit_code,
            intervention=intervention_meta,
        )
        if status == "failure":
            result.error = run_error or {
                "type": "NonZeroExit",
                "message": f"Replayed command exited with code {exit_code}",
            }
        write_replay_result(result, result_dir, self._masking)
        def _finish_capsule(removed: str | None) -> None:
            # The capsule's last file, so it is not written again after a seal.
            if removed is None:
                result.replay_capsule_ref = REPLAY_CAPSULE_FILE
            else:  # a reader must not look for the capsule
                intervention_meta["output_capsule_removed"] = removed
                result.replay_capsule_ref = None
                if self._masking is not None:
                    _capsule_not_masked(result)
            result.capsule_seal = self._source_seal
            write_replay_result(result, result_dir, self._masking)

        write_intervention_capsule(
            result_dir=result_dir,
            replay_id=replay_id,
            source_run_id=run_id,
            source_manifest=manifest,
            spec=spec,
            matched_index=matched_index,
            model_calls=mutated_model_calls,
            tool_calls=mutated_tool_calls,
            check_outcomes=check_outcomes,
            finish=_finish_capsule,
            source_tool_calls=tool_calls,
            keep_content=self._content.keep,
            masking_pipeline=self._masking,
        )
        return result

    def _forensic(
        self,
        run_id: str,
        manifest: dict[str, Any],
        model_calls: list[dict[str, Any]],
        tool_calls: list[dict[str, Any]],
        env_warnings: list[Any],
        schema_drift: list[dict[str, Any]] | None = None,
    ) -> ReplayResult:
        start = _now()
        t0 = time.monotonic()

        replay_id = new_ulid()
        result_dir = self._base_dir / replay_id
        result = ReplayResult(
            replay_id=replay_id,
            replay_of_run_id=run_id,
            mode="forensic",
            status="success",
            start_time=start,
            end_time=_now(),
            duration_ms=int((time.monotonic() - t0) * 1000),
            policy_flags_used=["--mode=forensic"],
            env_warnings=[w.as_dict() for w in env_warnings],
            model_calls_mocked=len(model_calls),
            tool_calls_mocked=0,  # ADR-0261: forensic executes nothing
            tool_calls_available=_servable_tool_count(tool_calls),
            tool_calls_recorded=len(tool_calls),
            schema_drift=schema_drift or None,
        )
        write_replay_result(result, result_dir)
        return result

    def _dry_run(
        self,
        run_id: str,
        manifest: dict[str, Any],
        evaluator: PolicyEvaluator,
        tool_calls: list[dict[str, Any]],
        env_warnings: list[Any],
        *,
        recorded_model_records: list[Any] | None = None,
        not_servable: dict[str, dict[str, Any]] | None = None,
        unreadable: dict[str, int] | None = None,
    ) -> ReplayResult:
        start = _now()
        t0 = time.monotonic()
        replay_id = new_ulid()
        result_dir = self._base_dir / replay_id
        not_servable = not_servable or {}

        # Intervention answers from every recorded call and runs nothing, so it
        # has no served tool call to cover another.
        withheld: ReplayContentWithheldError | None = None
        not_run: str | None = None
        reason: str | None = None
        if self._flags.mode == "intervention":
            withheld = _withheld_refusal(recorded_model_records or [], tool_calls)
            reason = not_reexecutable_reason(manifest)
            if withheld is not None:
                not_run = "the replay is refused because recorded content was withheld"
            elif reason is not None:
                not_run = "no command is re-executed"
        report = evaluator.dry_run_report(tool_calls, unreadable=unreadable, not_run=not_run)
        # Say what the real run would do with a capsule that records no
        # command: `mocked` refuses it (same message, same error), and
        # `intervention` emits the counterfactual streams without re-running.
        refusal: dict[str, Any] | None = None
        if self._flags.mode == "intervention" and withheld is not None:
            refusal = withheld.as_error()
            report = f"REFUSED: {visible(withheld)}\n\n{report}"
        if self._flags.mode == "mocked":
            # ADR-0319: each recorded model call replay cannot serve would run live.
            coverage = evaluator.coverage(tool_calls)
            unserved = not_servable_records(recorded_model_records or [], coverage)
            refused_sdk = refused_surfaces(recorded_model_records or [], coverage)
            if unserved:
                report += "Model calls mocked replay cannot serve (ADR-0319):\n" + "".join(
                    f"  [{_unserved_label(r, recorded_model_records or [])}] "
                    f"model call ({visible(system_of(r))}, "
                    f"{visible(endpoint_host(r) or 'host not recorded')})"
                    f"{visible(_why_unserved(r))}\n"
                    for r in unserved
                )
            # ADR-0306 r3c: unservable model calls made inside a served tool call.
            covered = covered_not_servable_records(recorded_model_records or [], coverage)
            if covered:
                report += (
                    "Model calls inside a served tool call (never made, ADR-0306 r3c):\n"
                    + "".join(
                        f"  [COVERED by {visible(outer.get('tool_name'))}] model call "
                        f"({visible(system_of(r))}, "
                        f"{visible(endpoint_host(r) or 'host not recorded')})\n"
                        for r, outer in covered
                    )
                )
            # ADR-0306 r3 amendment: each recorded observed tool call (a LangChain
            # tool not passed through wrap_tools) replay cannot serve.
            not_served = not_served_tool_calls(tool_calls, coverage)
            if not_served:
                report += "Tool calls mocked replay cannot serve (ADR-0306 r3):\n" + "".join(
                    not_served_dry_run_lines(tool_calls, coverage)
                )
            # ADR-0306 D8: what the replayed process will do with each
            # replay.yaml override -- the same table the real run reports.
            overrides = evaluator.override_report(tool_calls)
            if overrides:
                report += "Tool overrides (replay.yaml):\n" + "".join(
                    f"  {visible(o['tool_name'])}  "
                    f"allow={'true' if o['decision'] == 'allow' else 'false'}"
                    f"  honoured={'yes' if o['honoured'] else 'no'}  ({visible(o['reason'])})\n"
                    for o in overrides
                )
            message = refusal_message(manifest, "mocked")
            if message is None:
                report = _invocation_report(require_reexecution_plan(manifest, "mocked")) + report
            unenforceable = evaluator.unenforceable_overrides(tool_calls)
            surface_error = (
                ModelSurfaceNotServableError(
                    not_servable, refused_sdk,
                    count_content_withheld(recorded_model_records or [], coverage),
                )
                if not_servable else None
            )
            tool_error = ToolSurfaceNotServedError(not_served) if not_served else None
            withheld = _withheld_refusal(
                recorded_model_records or [], interceptable_tool_calls(tool_calls), coverage
            )
            if message is not None:
                refusal = {"type": CapsuleNotReplayableError.error_type, "message": message}
                report = f"REFUSED: {visible(message)}\n\n{report}"
            elif surface_error is not None and not self._flags.permissive:
                refusal = surface_error.as_error()
                report = f"REFUSED: {visible(surface_error)}\n\n{report}"
            elif withheld is not None:
                refusal = withheld.as_error()
                report = f"REFUSED: {visible(withheld)}\n\n{report}"
            elif tool_error is not None and not self._flags.permissive:
                refusal = tool_error.as_error()
                report = f"REFUSED: {visible(tool_error)}\n\n{report}"
            elif unenforceable:
                not_enforced = ReplayOverrideUnenforceableError(unenforceable)
                if self._flags.permissive:
                    report = (
                        f"WARNING ({not_enforced.kind}, --permissive): "
                        f"{visible(not_enforced)}\n\n{report}"
                    )
                else:
                    refusal = not_enforced.as_error()
                    report = f"REFUSED: {visible(not_enforced)}\n\n{report}"
            # Under --permissive these warn that a call runs; with content
            # withheld nothing runs, so they are not added.
            warns = message is None and withheld is None
            if surface_error is not None and self._flags.permissive and warns:
                report = (
                    f"WARNING ({surface_error.kind}, --permissive): "
                    f"{visible(surface_error)}\n\n{report}"
                )
            if tool_error is not None and self._flags.permissive and warns:
                report = (
                    f"WARNING ({tool_error.kind}, --permissive): "
                    f"{visible(tool_error)}\n\n{report}"
                )
            if self._flags.hermetic:
                # ADR-0322 D7: the dry run runs the same preflight as the real run.
                try:
                    if message is None:
                        self._check_recorded_cwd(require_reexecution_plan(manifest, "mocked"))
                    sandbox = self._select_sandbox()
                    scratch_like = Path(tempfile.gettempdir()) / f"nf_replay_{replay_id}"
                    check_writable(
                        [p for _r, p in self._hermetic_writable(scratch_like, self._work_dir)],
                        runtime_dir=os.environ.get("XDG_RUNTIME_DIR"),
                    )
                except HermeticUnavailableError as exc:
                    if refusal is None:
                        refusal = exc.as_error()
                        report = f"REFUSED: {visible(exc)}\n\n{report}"
                else:
                    report += (
                        f"Hermetic (ADR-0322): {sandbox.label()} preflight passed; the "
                        "replayed process tree would run with no network beyond its own "
                        "loopback (none at all under landlock) and a read-only filesystem "
                        + (
                            f"except the working directory ({self._work_dir}) "
                            if self._work_dir is not None else
                            f"except a private copy of the working directory ({Path.cwd()}), "
                            "discarded afterwards, "
                        )
                        + "and the replay's temporary directory.\n"
                    )
        elif self._flags.mode == "intervention" and refusal is None:
            if reason is not None:
                report = (
                    f"NOT RE-EXECUTED: {visible(reason)}; --mode intervention would emit "
                    f"the counterfactual streams only.\n\n{report}"
                )
            elif evaluator.has_deny_override():
                not_enforced = ReplayOverrideUnenforceableError(
                    evaluator.unheld_denies(tool_calls), intervention=True
                )
                if evaluator.intervention_refuses():
                    refusal = not_enforced.as_error()
                    report = f"REFUSED: {visible(not_enforced)}\n\n{report}"
                else:
                    report = (
                        f"WARNING ({not_enforced.kind}, --permissive): {visible(not_enforced)}"
                        f"\n\n{report}"
                    )

        result = ReplayResult(
            replay_id=replay_id,
            replay_of_run_id=run_id,
            mode=self._flags.mode,
            status="dry_run",
            start_time=start,
            end_time=_now(),
            duration_ms=int((time.monotonic() - t0) * 1000),
            policy_flags_used=self._flags.active_flag_names(),
            env_warnings=[w.as_dict() for w in env_warnings],
            model_calls_mocked=0,
            model_calls_not_servable=(
                max(
                    withheld.model_calls if withheld is not None else 0,
                    sum(int(v.get("count", 0)) for v in not_servable.values())
                    if self._flags.mode == "mocked" else 0,
                )
                if self._flags.mode == "mocked" or withheld is not None else None
            ),
            tool_calls_mocked=0,  # ADR-0261: a dry run executes nothing
            tool_calls_available=_servable_tool_count(tool_calls),
            tool_calls_recorded=len(tool_calls),
            error=refusal,
        )
        result_dir.mkdir(parents=True, exist_ok=True)
        _write_dry_run_report(result_dir, report)
        write_replay_result(result, result_dir)
        return result

    def _semantic(
        self,
        run_id: str,
        model_calls: list[dict[str, Any]],
        env_warnings: list[Any],
        schema_drift: list[dict[str, Any]] | None = None,
    ) -> ReplayResult:
        start = _now()
        t0 = time.monotonic()
        replay_id = new_ulid()
        result_dir = self._base_dir / replay_id

        texts = []
        for mc in model_calls:
            # Records use flat OTel-GenAI keys (gen_ai.response.choices), the
            # same shape the mock dispatcher reads — not a nested "response".
            choices = mc.get("gen_ai.response.choices", [])
            if choices:
                content = choices[0].get("message", {}).get("content") or ""
                texts.append(str(content))
        similarity = compare_responses(texts)

        result = ReplayResult(
            replay_id=replay_id,
            replay_of_run_id=run_id,
            mode="semantic",
            # A cut comparison is not a success: exit 0 would read as a result.
            status="failure" if similarity.incomplete else "success",
            exit_code=1 if similarity.incomplete else None,
            start_time=start,
            end_time=_now(),
            duration_ms=int((time.monotonic() - t0) * 1000),
            policy_flags_used=["--mode=semantic"],
            env_warnings=[w.as_dict() for w in env_warnings],
            model_calls_mocked=len(model_calls),
            similarity_score=similarity.score,
            matched_run_id=run_id if similarity.score is not None else None,
            divergence_reason=similarity.reason,
            schema_drift=schema_drift or None,
        )
        write_replay_result(result, result_dir)
        return result

    def _exact(
        self,
        run_id: str,
        env_lock: dict[str, Any],
        model_calls: list[dict[str, Any]],
        env_warnings: list[Any],
        schema_drift: list[dict[str, Any]] | None = None,
        *,
        manifest: dict[str, Any] | None = None,
        unreadable: dict[str, int] | None = None,
    ) -> ReplayResult:
        start = _now()
        t0 = time.monotonic()
        replay_id = new_ulid()
        result_dir = self._base_dir / replay_id

        reasons = [
            message
            for _code, message in exact_findings(
                env_lock, model_calls, schema_drift, manifest,
                drift_unchecked=self._schema_drift_check is not None,
                unreadable=unreadable,
                not_recorded=calls_not_recorded(self._capsule_dir),
            )
        ]
        # Requests that carry inputs to hash, counted up to the first call with no seed.
        hash_count = 0
        for mc in model_calls:
            if any(k.startswith("gen_ai.request.") for k in mc):
                hash_count += 1
            if mc.get("gen_ai.request.seed") in (None, ""):
                break

        eligible = len(reasons) == 0

        result = ReplayResult(
            replay_id=replay_id,
            replay_of_run_id=run_id,
            mode="exact",
            # Ineligible is a verdict, not a success: it was a green tick and
            # exit 0 for a capsule that cannot be replayed exactly (review
            # replay-lineage-registry-09).
            status="success" if eligible else "failure",
            exit_code=None if eligible else 1,
            divergence_reason=None if eligible else "; ".join(reasons),
            start_time=start,
            end_time=_now(),
            duration_ms=int((time.monotonic() - t0) * 1000),
            policy_flags_used=["--mode=exact"],
            env_warnings=[w.as_dict() for w in env_warnings],
            model_calls_mocked=len(model_calls),
            exact_eligible=eligible,
            exact_hash_count=hash_count,
            exact_reasons=reasons,
            schema_drift=schema_drift or None,
        )
        write_replay_result(result, result_dir)
        return result

    def _mocked(
        self,
        manifest: dict[str, Any],
        run_id: str,
        model_calls: list[dict[str, Any]],
        tool_calls: list[dict[str, Any]],
        evaluator: PolicyEvaluator,
        env_warnings: list[Any],
        schema_drift: list[dict[str, Any]] | None = None,
        *,
        not_servable: dict[str, dict[str, Any]] | None = None,
        refused_sdk: dict[str, int] | None = None,
        content_withheld: int = 0,
        withheld: ReplayContentWithheldError | None = None,
        unreadable: dict[str, int] | None = None,
    ) -> ReplayResult:
        start = _now()
        t0 = time.monotonic()
        replay_id = new_ulid()
        result_dir = self._base_dir / replay_id
        not_servable = not_servable or {}

        try:
            plan = require_reexecution_plan(manifest, "mocked")
        except CapsuleNotReplayableError as exc:
            # Refused before anything is spawned, and recorded: an adapter
            # capsule's `@framework:name` label is not a program.
            refused = ReplayResult(
                replay_id=replay_id,
                replay_of_run_id=run_id,
                mode="mocked",
                status="aborted",
                start_time=start,
                end_time=_now(),
                duration_ms=int((time.monotonic() - t0) * 1000),
                policy_flags_used=self._flags.active_flag_names(),
                env_warnings=[w.as_dict() for w in env_warnings],
                tool_calls_recorded=len(tool_calls),
                schema_drift=schema_drift or None,
                error=exc.as_error(),
                fidelity=fidelity_not_run(
                    "the replay was refused before the command ran"
                ).as_dict(),
            )
            write_replay_result(refused, result_dir, self._masking)
            return refused

        # ADR-0319: a recorded model call replay cannot serve would run live
        # under a "mocked" label -- a strict replay refuses to start; under
        # --permissive it runs and is reported (below).
        if not_servable and not self._flags.permissive:
            surface_error = ModelSurfaceNotServableError(
                not_servable, refused_sdk, content_withheld
            )
            refused = ReplayResult(
                replay_id=replay_id,
                replay_of_run_id=run_id,
                mode="mocked",
                status="aborted",
                start_time=start,
                end_time=_now(),
                duration_ms=int((time.monotonic() - t0) * 1000),
                policy_flags_used=self._flags.active_flag_names(),
                env_warnings=[w.as_dict() for w in env_warnings],
                model_calls_not_servable=surface_error.count,
                tool_calls_recorded=len(tool_calls),
                schema_drift=schema_drift or None,
                error=surface_error.as_error(),
            )
            write_replay_result(refused, result_dir, self._masking)
            return refused

        # A capsule that does not store its content is refused under --permissive
        # too: nothing recorded could answer, and nothing could be called faithful.
        if withheld is not None:
            refused = ReplayResult(
                replay_id=replay_id,
                replay_of_run_id=run_id,
                mode="mocked",
                status="aborted",
                start_time=start,
                end_time=_now(),
                duration_ms=int((time.monotonic() - t0) * 1000),
                policy_flags_used=self._flags.active_flag_names(),
                env_warnings=[w.as_dict() for w in env_warnings],
                model_calls_not_servable=max(
                    withheld.model_calls,
                    sum(int(v.get("count", 0)) for v in not_servable.values()),
                ),
                tool_calls_recorded=len(tool_calls),
                schema_drift=schema_drift or None,
                error=withheld.as_error(),
                fidelity=fidelity_not_run(
                    "the replay was refused before the command ran"
                ).as_dict(),
            )
            write_replay_result(refused, result_dir, self._masking)
            return refused

        # ADR-0306 r3 amendment: recorded observed tool calls (LangChain tools
        # not passed through wrap_tools) whose results cannot be served -- a
        # strict replay refuses to start, as for an unservable model surface
        # (ADR-0319); under --permissive it runs, and each such call is refused
        # unless --allow-unknown-mutation lets it run live.
        not_served = not_served_tool_calls(tool_calls, evaluator.coverage(tool_calls))
        if not_served and not self._flags.permissive:
            tool_error = ToolSurfaceNotServedError(not_served)
            refused = ReplayResult(
                replay_id=replay_id,
                replay_of_run_id=run_id,
                mode="mocked",
                status="aborted",
                start_time=start,
                end_time=_now(),
                duration_ms=int((time.monotonic() - t0) * 1000),
                policy_flags_used=self._flags.active_flag_names(),
                env_warnings=[w.as_dict() for w in env_warnings],
                tool_calls_recorded=len(tool_calls),
                schema_drift=schema_drift or None,
                error=tool_error.as_error(),
                fidelity=fidelity_not_run(
                    "the replay was refused before the command ran"
                ).as_dict(),
            )
            write_replay_result(refused, result_dir, self._masking)
            return refused

        # ADR-0306 D8 / owner Q5: an `allow: false` override on a transport
        # replay cannot intercept could not be enforced -- a strict replay
        # refuses to start rather than break that promise; --permissive starts
        # and reports it (below).
        unenforceable = evaluator.unenforceable_overrides(tool_calls)
        if unenforceable and not self._flags.permissive:
            unenforceable_error = ReplayOverrideUnenforceableError(unenforceable)
            refused = ReplayResult(
                replay_id=replay_id,
                replay_of_run_id=run_id,
                mode="mocked",
                status="aborted",
                start_time=start,
                end_time=_now(),
                duration_ms=int((time.monotonic() - t0) * 1000),
                policy_flags_used=self._flags.active_flag_names(),
                env_warnings=[w.as_dict() for w in env_warnings],
                tool_calls_recorded=len(tool_calls),
                schema_drift=schema_drift or None,
                error=unenforceable_error.as_error(),
                fidelity=fidelity_not_run(
                    "the replay was refused before the command ran"
                ).as_dict(),
            )
            write_replay_result(refused, result_dir, self._masking)
            return refused

        # ADR-0322: --hermetic runs only inside a sandbox that the preflight
        # proved can be built here; otherwise it is refused, never run un-isolated.
        sandbox: Sandbox | None = None
        self._connections_blocked: int | None = None  # ADR-0367: set by the spawn below
        recorded_cwd = plan.cwd if plan.source == "process_invocation" else None
        # A sandboxed command gets a temporary directory of its own for the
        # replay's queues and event log, never the result directory, which is
        # created only after it has exited.
        scratch: tempfile.TemporaryDirectory[str] | None = None
        writable: list[tuple[str, Path]] = []
        # ADR-0322 D4: the caller's directory is copied, and the copy is what the
        # command can write. Its parent stays unwritable, so it cannot be swapped.
        copy_dir: tempfile.TemporaryDirectory[str] | None = None
        workspace: Workspace | None = None
        if self._flags.hermetic:
            scratch = tempfile.TemporaryDirectory(
                prefix="nf_replay_", ignore_cleanup_errors=True
            )
            writable = self._hermetic_writable(
                Path(scratch.name), self._work_dir or recorded_cwd
            )
            try:
                self._check_recorded_cwd(plan)
                sandbox = self._select_sandbox()
                check_writable(
                    [path for _role, path in writable],
                    runtime_dir=os.environ.get("XDG_RUNTIME_DIR"),
                )
                if self._work_dir is None:  # a server's directory is already its own
                    copy_dir = tempfile.TemporaryDirectory(
                        prefix="nf_workspace_", ignore_cleanup_errors=True
                    )
                    workspace = self._copy_workspace(writable[0][1], Path(copy_dir.name))
            except HermeticUnavailableError as exc:
                scratch.cleanup()
                if copy_dir is not None:
                    copy_dir.cleanup()
                refused = ReplayResult(
                    replay_id=replay_id,
                    replay_of_run_id=run_id,
                    mode="mocked",
                    status="aborted",
                    start_time=start,
                    end_time=_now(),
                    duration_ms=int((time.monotonic() - t0) * 1000),
                    policy_flags_used=self._flags.active_flag_names(),
                    env_warnings=[w.as_dict() for w in env_warnings],
                    tool_calls_recorded=len(tool_calls),
                    schema_drift=schema_drift or None,
                    error=exc.as_error(),
                    fidelity=fidelity_not_run(
                        "the replay was refused before the command ran"
                    ).as_dict(),
                )
                write_replay_result(refused, result_dir, self._masking)
                return refused

        policy = self._flags.divergence_policy
        # ADR-0321: how the recorded files are before anything runs, so that a file
        # left as the capture wrote it is not read as written by the replay.
        files_cwd = self._work_dir or Path.cwd()
        if workspace is not None:
            files_cwd = workspace.root
        # A sandboxed or service replay: what the capsule or the command names is
        # read only inside the command's working directory (`_reach.py`).
        confined_to = writable[0][1] if writable else self._work_dir  # writable: hermetic
        if workspace is not None:
            confined_to = workspace.root
        reach = None if confined_to is None else Reach(confined_to)
        files_before = recorded_file_signatures(
            self._capsule_dir, manifest, cwd=files_cwd, home=Path.home(), reach=reach
        )
        try:
            exit_code, run_error, events, outputs = self._run_replay_subprocess(
                plan.command,
                mark_recorded_pack(
                    _mark_rewritten_calls(self._capsule_dir, model_calls), self._recorded_pack
                ),
                mark_recorded_pack(tool_calls, self._recorded_pack),
                divergence_policy=policy,
                tool_policy=evaluator.tool_policy_table(),
                install_required=evaluator.has_deny_override(),
                sandbox=sandbox,
                writable=[path for _role, path in writable],
                plan=plan,
                sources=None if workspace is None else {writable[0][1]: workspace.root},
            )
        finally:
            if scratch is not None:
                scratch.cleanup()
        # A server's sandbox lists what its command may read; this process looks no
        # further into the launched program than that.
        readable = getattr(sandbox, "readable", None)
        if readable is not None:
            readable = [*readable, *(path for _role, path in writable)]
        report = summarize(
            model_calls, tool_calls, events,
            divergence_policy=policy, substitute_tools=True,
            adapter_runs_expected=plan.adapter_runs_expected,
            # Resolved as the replay launched it, before any sandbox wrap.
            launched_program=LaunchedProgram(launched_program_problem(
                plan.command,
                cwd=self._work_dir or plan.cwd or Path.cwd(),
                path=os.environ.get("PATH"),
                readable=readable,
            )),
        )
        if unenforceable:  # --permissive: a warning on the result, not a failure
            message = ReplayOverrideUnenforceableError.describe(unenforceable)
            report.divergences[:0] = [
                {
                    "kind": ReplayOverrideUnenforceableError.kind,
                    "message": message,
                    "tool_name": u["tool_name"],
                    "transports": u["transports"],
                }
                for u in unenforceable
            ]
        report.model_calls_not_servable_by_system = not_servable
        if not_servable:  # --permissive: a warning on the result, not a failure
            report.divergences[:0] = [{
                "kind": ModelSurfaceNotServableError.kind,
                "message": (
                    "recorded model calls mocked replay cannot serve were not served "
                    f"from the capsule ({describe_by_system(not_servable)}): "
                    "a call replay intercepts gets no recorded response "
                    "and does not reach the network; a call it does not intercept reaches "
                    "its server unless --hermetic blocks it; "
                    f"{describe_live_count(report.model_calls_live)}"
                ),
                "by_system": {k: dict(v) for k, v in not_servable.items()},
            }]
        report.tool_calls_not_served_by_surface = not_served
        if not_served:  # --permissive: a warning on the result, not a failure
            report.divergences[:0] = [{
                "kind": ToolSurfaceNotServedError.kind,
                "message": (
                    "recorded tool calls mocked replay cannot serve were refused, or run "
                    "live under --allow-unknown-mutation and counted in tool_calls_live, "
                    f"if the workload made them ({describe_not_served(not_served)})"
                ),
                "by_surface": {k: dict(v) for k, v in not_served.items()},
            }]
        report.tool_overrides = evaluator.override_report(tool_calls)
        status = "success" if exit_code == 0 else "failure"
        # ADR-0300: under the default fail-closed policy a divergence fails the
        # replay even if the workload caught the dispatcher's exception and
        # exited 0 -- the exit code alone would overstate fidelity.
        if report.diverged and policy == "fail":
            status = "failure"
            if run_error is None:
                run_error = {
                    "type": "ReplayDivergence",
                    "message": report.divergence_reason or "replay diverged",
                }
        # --refuse-undeclared: the reply was refused before an undeclared function
        # ran; the replay stops there (aborted), whatever the workload then did.
        undeclared_refusals = [
            d for d in report.divergences
            if d.get("kind") == ReplayUndeclaredToolError.kind
        ]
        if undeclared_refusals:
            status = "aborted"
            run_error = {
                "type": ReplayUndeclaredToolError.error_type,
                "message": str(undeclared_refusals[0].get("message", "undeclared tool refused")),
            }

        # ADR-0321: the replay capsule `nova diff` compares with the original,
        # then the outcome-equivalence verdict over it.
        end = _now()
        stdout, stderr = outputs if outputs is not None else (None, None)
        # The replay capsule's last file: the engine hands this to the capsule
        # writer, which calls it before the capsule is sealed.
        def _finish(replay_capsule: Path | None) -> ReplayResult:
            file_events = events
            if workspace is not None:  # bwrap shows the copy at the source's path
                file_events = relocate_events(events, writable[0][1], workspace.root)
            fidelity = compute_fidelity(
                capsule_dir=self._capsule_dir,
                manifest=manifest,
                model_calls=model_calls,
                tool_calls=tool_calls,
                events=file_events,
                report=report,
                exit_code=exit_code,
                run_error=run_error,
                stdout=stdout,
                stderr=stderr,
                replay_capsule=replay_capsule,
                # Where the replayed command's relative paths were resolved.
                cwd=files_cwd,
                home=Path.home(),
                files_before=files_before,
                enforce_requests=not self._flags.allow_request_changes,
                reach=reach,
                unreadable=unreadable,
            )
            result = ReplayResult(
                replay_id=replay_id,
                replay_of_run_id=run_id,
                mode="mocked",
                status=status,
                start_time=start,
                end_time=end,
                duration_ms=int((time.monotonic() - t0) * 1000),
                policy_flags_used=self._flags.active_flag_names(),
                env_warnings=[w.as_dict() for w in env_warnings],
                exit_code=exit_code,
                schema_drift=schema_drift or None,
                schema_drift_check=self._schema_drift_check,
                fidelity=fidelity.as_dict(self._content),
                replay_capsule_ref=REPLAY_CAPSULE_FILE,
                hermetic=self._hermetic_block(sandbox, writable, workspace),
                capsule_seal=self._source_seal,
                **_contract_fields(report),
            )
            if status in ("failure", "aborted"):  # aborted: run_error is always set here
                result.error = run_error or {
                    "type": "NonZeroExit",
                    "message": f"Replayed command exited with code {exit_code}",
                }
            if replay_capsule is None and self._masking is not None:
                _capsule_not_masked(result)
            write_replay_result(result, result_dir, self._masking)
            return result

        written = write_mocked_replay_capsule(
            result_dir=result_dir,
            replay_id=replay_id,
            source_run_id=run_id,
            source_manifest=manifest,
            model_calls=model_calls,
            tool_calls=tool_calls,
            events=events,
            exit_code=exit_code,
            status=status,
            stdout=stdout,
            stderr=stderr,
            created_at=start,
            finished_at=end,
            finish=_finish,
            command_environ=(
                None if self._work_dir is None else server_env(os.environ, self._work_dir)
            ),
            masking_pipeline=self._masking,
        )
        if copy_dir is not None:  # read by the fidelity check above, then discarded
            copy_dir.cleanup()
        return written

    @staticmethod
    def _copy_workspace(source: Path, into: Path) -> Workspace:
        try:
            return copy_workspace(source, into / "tree")
        except WorkspaceError as exc:
            raise HermeticUnavailableError(
                "workspace",
                f"--hermetic cannot isolate this replay: the working directory {source} "
                f"cannot be copied ({exc}). Nothing was run. Run the replay from a "
                "directory that holds only the workload.",
            ) from exc

    def _run_mocked_subprocess(
        self,
        command: list[str],
        model_calls: list[dict[str, Any]],
        tool_calls: list[dict[str, Any]] | None = None,
        *,
        divergence_policy: str = "warn",
        plan: ReexecutionPlan | None = None,
    ) -> tuple[int, dict[str, Any] | None]:
        """Run the replayed command; return its exit code and why it stopped.

        The second element is ``None`` for an ordinary exit (the code says it
        all) and a populated error for a timeout or a launch failure, where the
        exit code alone would misdescribe what happened. The dispatchers' event
        log is kept in ``_replay_events``.
        """
        code, error, self._replay_events, _outputs = self._run_replay_subprocess(
            command, model_calls, tool_calls, divergence_policy=divergence_policy,
            plan=plan,
        )
        return code, error

    def _run_replay_subprocess(
        self,
        command: list[str],
        model_calls: list[dict[str, Any]],
        tool_calls: list[dict[str, Any]] | None = None,
        *,
        divergence_policy: str = "warn",
        tool_policy: dict[str, Any] | None = None,
        install_required: bool = False,
        sandbox: Sandbox | None = None,
        writable: list[Path] | None = None,
        plan: ReexecutionPlan | None = None,
        sources: dict[Path, Path] | None = None,
    ) -> tuple[
        int, dict[str, Any] | None, list[dict[str, Any]], tuple[bytes, bytes] | None
    ]:
        """As ``_run_mocked_subprocess``, plus the dispatchers' event log and the
        process's captured ``(stdout, stderr)`` (``None`` if it did not finish).

        ``tool_calls=None`` installs no tool dispatcher (tools run live);
        a list -- even an empty one -- installs ``MockToolDispatcher`` on
        ``mcp.ClientSession.call_tool`` (ADR-0300). ``tool_policy`` is the
        resolved ``replay.yaml`` override table the dispatcher enforces
        (ADR-0306 D8); ``install_required`` stops the process if the
        dispatchers cannot be installed even under ``--permissive``.
        ``sandbox`` (ADR-0322) runs the command confined, where only ``writable``
        (the working directory and the replay's temporary directory) can be written --
        a directory in ``sources`` is replaced by its private copy;
        the temp dir holding the queues and the event log is then created inside the
        last of them, so it needs no bind of its own.
        A *plan*
        from an adapter capsule's recorded process invocation (ADR-0306 Q7) runs
        in the recorded working directory with stdin closed, and tells the
        process how many adapter runs the capsule recorded.
        """
        writable = list(writable or [])
        temp_parent = writable[-1] if sandbox is not None and writable else None
        temp_root = temp_parent or Path(tempfile.gettempdir())
        capsule = sealed_capsule_containing(temp_root)
        if capsule is not None:  # the queues and the event log would be written there
            return 1, {
                "type": "ReplayLaunchError",
                "message": (
                    f"the replay's temporary directory {temp_root} is inside the sealed "
                    f"capsule {capsule}; the command was not run"
                ),
            }, [], None
        if temp_parent is not None:
            temp_parent.mkdir(parents=True, exist_ok=True)
        # The sandboxed command can write here: what it left is never followed on cleanup.
        with tempfile.TemporaryDirectory(
            prefix="nf_replay_", dir=temp_parent, ignore_cleanup_errors=True
        ) as tmp:
            site_dir = Path(tmp) / "site"
            site_dir.mkdir()
            write_replay_site(site_dir)

            # The full model-call stream, as before ADR-0300: the dispatcher
            # selects the servable records itself (one implementation, in
            # `_contract.model_queues`).
            queue_path = Path(tmp) / "model_queue.json"
            queue_path.write_text(json.dumps(model_calls))
            (Path(tmp) / CONTACTED_URLS_FILE).write_text(json.dumps([
                event["url"]
                for event in _read_jsonl(self._capsule_dir / "network_events.jsonl")
                if isinstance(event, dict) and isinstance(event.get("url"), str)
            ]))
            events_path = Path(tmp) / "replay_events.jsonl"

            # A service's environment holds its credentials: its command gets a few.
            env = (
                dict(os.environ) if self._work_dir is None
                else server_env(os.environ, self._work_dir)
            )
            env["NOVAFABRIC_REPLAY_QUEUE_PATH"] = str(queue_path)
            env["NOVAFABRIC_REPLAY_EVENTS_PATH"] = str(events_path)
            env["NOVAFABRIC_REPLAY_DIVERGENCE_POLICY"] = divergence_policy
            env["NOVAFABRIC_REPLAY_MODE"] = "mocked"
            # Pydantic AI looks for a newer release once a day: a connection no
            # capsule recorded, which a strict replay fails on.
            env.setdefault("PYDANTIC_AI_NO_VERSION_CHECK", "1")
            env.pop(REQUEST_CHANGES_ENV, None)
            env.pop(LIVE_MODEL_CALLS_ENV, None)  # only this replay's flags decide
            env.pop(SENDS_BLOCKED_ENV, None)
            # ADR-0319: every Python process of the replayed tree
            # reports in to the same event log; the one started here is `root`.
            env[OBSERVE_ENV] = str(events_path)
            env[SITE_ENV] = str(site_dir)
            env[ROLE_ENV] = "root"
            # ADR-0306 D7: the mutation classes the operator's ladder flags
            # permit -- an unmatched `record.tool` call may run live under
            # --permissive only for these. From the command line, never the capsule.
            flags = getattr(self, "_flags", None) or ReplayFlags()
            env[TOOL_LADDER_ENV] = ",".join(c for c in MUTATION_CLASSES if flags.permits(c))
            # A changed model request diverges in `mocked` only: an intervention
            # changes what is sent on purpose.
            if flags.mode == "mocked" and not flags.allow_request_changes:
                env[REQUEST_CHANGES_ENV] = REQUEST_CHANGES_FAIL
            # An intervention tolerates divergences, but sends a model request with no
            # recorded answer only under --permissive (mocked: the policy decides).
            if flags.mode == "intervention" and not flags.permissive:
                env[LIVE_MODEL_CALLS_ENV] = LIVE_MODEL_CALLS_REFUSE
            if flags.mode == "mocked" and flags.refuse_undeclared:
                env[REFUSE_UNDECLARED_ENV] = "1"
            else:  # an inherited value never switches the refusal on
                env.pop(REFUSE_UNDECLARED_ENV, None)
            env.pop("NOVAFABRIC_REPLAY_TOOL_QUEUE_PATH", None)
            env.pop(TOOL_POLICY_ENV, None)
            env.pop(INSTALL_REQUIRED_ENV, None)
            env.pop(ADAPTER_RUNS_ENV, None)
            if plan is not None and plan.adapter_runs_expected is not None:
                env[ADAPTER_RUNS_ENV] = str(plan.adapter_runs_expected)
            if tool_calls is not None:
                tool_queue_path = Path(tmp) / "tool_queue.json"
                tool_queue_path.write_text(json.dumps(tool_calls))
                env["NOVAFABRIC_REPLAY_TOOL_QUEUE_PATH"] = str(tool_queue_path)
                if tool_policy is not None:
                    policy_path = Path(tmp) / "tool_policy.json"
                    policy_path.write_text(json.dumps(tool_policy))
                    env[TOOL_POLICY_ENV] = str(policy_path)
                if install_required:
                    env[INSTALL_REQUIRED_ENV] = "1"
            existing = env.get("PYTHONPATH", "")
            env["PYTHONPATH"] = f"{site_dir}:{existing}" if existing else str(site_dir)

            recorded_cwd = (
                plan.cwd if plan is not None and plan.source == "process_invocation" else None
            )
            spawn_cwd = self._work_dir or recorded_cwd
            trace: ConnectTrace | None = None
            if sandbox is not None:
                env = sandbox.environment(env, Path(tmp))
                if isinstance(sandbox, LandlockSandbox):
                    env[SENDS_BLOCKED_ENV] = "1"
                binds = writable or [Path(tmp)]
                run_in = (spawn_cwd or Path.cwd()).resolve()
                if sources:
                    command = sandbox.wrap(command, writable=binds, cwd=run_in, sources=sources)
                    if isinstance(sandbox, LandlockSandbox) and run_in in sources:
                        env["PWD"] = str(sources[run_in])
                else:
                    command = sandbox.wrap(command, writable=binds, cwd=spawn_cwd or Path.cwd())
                # ADR-0367: strace outside the bubblewrap sandbox counts its failed connects.
                if isinstance(sandbox, HermeticSandbox):
                    trace = sandbox.trace_connects(command, writable=binds)
                    command = trace.command
            if spawn_cwd is not None:
                code, error, outputs = self._spawn(
                    command, env, cwd=spawn_cwd,
                    # A service's standard input is not the replayed command's either.
                    stdin_devnull=recorded_cwd is not None or self._work_dir is not None,
                )
            else:
                code, error, outputs = self._spawn(command, env)
            if trace is not None:
                self._connections_blocked = trace.blocked()
            return code, error, read_events(events_path), outputs

    def _hermetic_block(
        self,
        sandbox: Sandbox | None,
        writable: list[tuple[str, Path]],
        workspace: Workspace | None = None,
    ) -> dict[str, Any] | None:
        """The result's ``hermetic`` block; only bwrap can carry strace's count (ADR-0367)."""
        if sandbox is None:
            return None
        if isinstance(sandbox, HermeticSandbox):
            block = sandbox.describe(
                writable, connections_blocked=getattr(self, "_connections_blocked", None)
            )
        else:
            block = sandbox.describe(writable)
        if workspace is not None:
            files_written, files_removed = workspace.changes()
            block.update(
                working_directory_mode="copy-on-write",
                files_written_in_overlay=files_written,
                files_removed_in_overlay=files_removed,
                files_not_copied=workspace.skipped,
            )
        return block

    def _select_sandbox(self) -> Sandbox:
        """The backend ``--hermetic-backend`` names. With a ``work_dir`` (the server)
        only bubblewrap: the host tree must be read-only, which Landlock does not
        give for permissions, ownership or timestamps. It is also limited to what
        the replayed program needs to read."""
        if self._work_dir is None:
            return select_sandbox(self._flags.hermetic_backend)
        try:
            sandbox = select_sandbox(MECHANISM)
        except HermeticUnavailableError as exc:
            raise read_only_host_required(exc) from exc
        return confine_reads(
            sandbox,
            protected=[self._capsule_dir.parent, self._base_dir, *self._protected_paths],
        )

    def _check_recorded_cwd(self, plan: ReexecutionPlan) -> None:
        """``--hermetic`` without a ``work_dir``: a recorded working directory is
        writable only when this process runs from it."""
        if self._work_dir is None and plan.source == "process_invocation" and plan.cwd:
            check_recorded_directory(plan.cwd, invoking=Path.cwd())

    @staticmethod
    def _hermetic_writable(
        temp_dir: Path, cwd: Path | None = None
    ) -> list[tuple[str, Path]]:
        """ADR-0322 (owner, 2026-11-20): the directories
        ``--hermetic`` makes writable -- the replayed process's working directory (its
        outputs; the engine's ``work_dir``, else an adapter capsule's recorded one,
        ADR-0306 Q7, which :meth:`_check_recorded_cwd` holds to this process's, else
        this process's) and the replay's temporary directory; the rest of the host
        stays read-only."""
        return [
            ("working_directory", (cwd or Path.cwd()).resolve()),
            ("replay_temp_dir", temp_dir.resolve()),
        ]

    @staticmethod
    def _spawn(
        command: list[str],
        env: dict[str, str],
        *,
        cwd: Path | None = None,
        stdin_devnull: bool = False,
    ) -> tuple[int, dict[str, Any] | None, tuple[bytes, bytes] | None]:
        """Run *command*; return its exit code, why it stopped, and its output.

        The output -- ``(stdout, stderr)`` -- is captured as it always was (the
        replayed process never wrote to the terminal) and is ``None`` when the
        process did not run to completion (ADR-0321 compares it). *cwd* and
        *stdin_devnull* are passed only when set (an adapter capsule's recorded
        invocation, ADR-0306 Q7); a ``nova capture`` capsule's spawn is unchanged.
        """
        extra: dict[str, Any] = {}
        if cwd is not None:
            extra["cwd"] = cwd
        if stdin_devnull:
            extra["stdin"] = subprocess.DEVNULL
        try:
            proc = subprocess.run(
                command, env=env, capture_output=True,
                timeout=REPLAY_SUBPROCESS_TIMEOUT_S, **extra,
            )
            stdout = getattr(proc, "stdout", None)
            stderr = getattr(proc, "stderr", None)
            return proc.returncode, None, (
                stdout if isinstance(stdout, bytes) else b"",
                stderr if isinstance(stderr, bytes) else b"",
            )
        except subprocess.TimeoutExpired:
            # 124 is the conventional shell timeout code, but a command may
            # legitimately exit 124 itself — so the code alone cannot say
            # which happened. Reporting this as "exited with code 124" (as
            # this path used to, via the NonZeroExit branch) states something
            # that did not occur: the command did not exit, it was killed.
            return 124, {
                "type": "ReplayTimeout",
                "message": (
                    "the replayed command did not finish within "
                    f"{REPLAY_SUBPROCESS_TIMEOUT_S}s and was terminated; it "
                    "did not exit on its own"
                ),
            }, None
        except Exception as exc:
            # The command may never have launched. "exited with code 1" would
            # assert an exit that never happened.
            return 1, {
                "type": "ReplayLaunchError",
                "message": f"the replayed command could not be run: {exc}",
            }, None
