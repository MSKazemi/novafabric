"""Replay workspace read surface: what a replay of this run would do (issue #269).

``GET /api/runs/{run_id}/replayability`` returns, for one run, the two answers
the dashboard's Replay workspace needs before anyone replays anything:

- ``current`` -- what a **strict** ``mocked`` replay would do with the capsule,
  classified now by this server's ``novafabric`` with
  :func:`novafabric.replay._replayability_summary.assess` over the same members
  ``assess_capsule`` reads: the same predicates ``nova replay`` and
  ``nova replay --dry-run`` use, so the two cannot disagree. Nothing is executed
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
request, a response or tool arguments. The scan, each file and the rows are bounded.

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

import json
import os
import stat
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, Final, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from novafabric.serve.capsule_loader import load_capsule_manifest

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
_REPLAY_POLICY: Final[str] = "replay.yaml"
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
#: Directories examined per scanned root, newest name first (replay ids are ULIDs).
MAX_SCANNED_DIRS: Final[int] = 2000
#: Replay results returned, newest first; the rest are counted in ``recorded_replays_not_listed``.
MAX_LISTED_REPLAYS: Final[int] = 10
#: Per-call rows returned per replay; the rest are counted in ``calls_not_listed``.
MAX_CALL_ROWS: Final[int] = 200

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
    "tool_calls_refused",
    "tool_calls_not_interceptable",
    "network_connections_live",
    "network_connections_unserved",
    "child_processes_unobserved",
)

CallProvenanceKind = Literal["served", "live", "refused", "unmatched", "unknown"]
CallsState = Literal["present", "absent", "invalid", "over_limit"]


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
    #: Recorded counters (see :data:`_RESULT_COUNTERS` / :data:`_CONTRACT_COUNTERS`).
    counts: dict[str, int | None] = {}
    calls: list[CallProvenance] = []
    calls_state: CallsState = "absent"
    calls_not_listed: int = 0
    calls_error: str | None = None


def replays_root() -> Path:
    """``$NOVAFABRIC_HOME/replays``, resolved per request (no import-time IO)."""
    from novafabric._paths import default_replays_dir  # noqa: PLC0415

    return default_replays_dir()


def _candidate_dirs(root: Path) -> list[Path]:
    """Real (non-link) child directories of *root*, newest name first, bounded."""
    try:
        with os.scandir(root) as it:
            names = [e.name for e in it if e.is_dir(follow_symlinks=False)]
    except OSError:
        return []
    names.sort(reverse=True)
    return [root / n for n in names[:MAX_SCANNED_DIRS]]


def _read_bounded(path: Path, limit: int) -> str | None:
    """*path* as text, ``None`` when absent or not a regular file; raises over *limit*."""
    from novafabric._capsule_fs import read_required_capsule_member  # noqa: PLC0415

    try:
        st = os.lstat(path)
    except OSError:
        return None
    if not stat.S_ISREG(st.st_mode):
        return None
    if st.st_size > limit:
        raise _OverLimitError(OverLimit(member=path.name, size_bytes=st.st_size, max_bytes=limit))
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
    for key in _CONTRACT_COUNTERS:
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
    import yaml  # noqa: PLC0415

    try:
        manifest_text = _read_bounded(replay_dir / _REPLAY_CAPSULE_FILE, MAX_RESULT_BYTES)
        if manifest_text is None:
            return [], "absent", 0, None
        manifest = yaml.safe_load(manifest_text)
        if not isinstance(manifest, dict) or manifest.get("replay_mode") != "mocked":
            # An intervention's counterfactual capsule holds substituted streams,
            # not what the replay served: no per-call provenance to show.
            return [], "absent", 0, None
        rows: list[CallProvenance] = []
        streams: tuple[tuple[Literal["model", "tool"], str], ...] = (
            ("model", _MODEL_CALLS),
            ("tool", _TOOL_CALLS),
        )
        for stream, member in streams:
            text = _read_bounded(replay_dir / member, MAX_REPLAY_STREAM_BYTES)
            for record in _jsonl(text):
                row = _call_row(stream, record)
                if row is not None:
                    rows.append(row)
    except _OverLimitError as over:
        info = over.info
        message = (
            f"{info.member} is {info.size_bytes} bytes, over the {info.max_bytes}-byte bound "
            "this view reads; no call was listed"
        )
        return [], "over_limit", 0, message
    except Exception as exc:  # noqa: BLE001 -- unusable member: reported, never a 500
        return [], "invalid", 0, _error_text(exc)
    return rows[:MAX_CALL_ROWS], "present", max(0, len(rows) - MAX_CALL_ROWS), None


def _parse_result(path: Path, run_id: str) -> dict[str, Any] | None:
    """The result at *path* when it is a replay of *run_id*; ``None`` otherwise."""
    import yaml  # noqa: PLC0415

    try:
        text = _read_bounded(path, MAX_RESULT_BYTES)
    except Exception:  # noqa: BLE001 -- an oversized or unusable file is not this run's
        return None
    if text is None or run_id not in text:  # cheap filter before parsing
        return None
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError:
        return None
    if not isinstance(doc, dict) or doc.get("replay_of_run_id") != run_id:
        return None
    return doc


def _recorded_replay(replay_dir: Path, doc: dict[str, Any]) -> RecordedReplay:
    from novafabric.capture.secrets import redact_secrets_in_text  # noqa: PLC0415

    calls, calls_state, not_listed, calls_error = _calls(replay_dir)
    fidelity = doc.get("fidelity")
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
        counts=_counts(doc),
        calls=calls,
        calls_state=calls_state,
        calls_not_listed=not_listed,
        calls_error=calls_error,
    )


def recorded_replays(
    run_id: str, roots: list[Path]
) -> tuple[list[RecordedReplay], int, str | None]:
    """Replay results of *run_id* under *roots*, newest first: ``(listed, not_listed, error)``."""
    try:
        seen: set[Path] = set()
        found: list[tuple[str, Path, dict[str, Any]]] = []
        for root in roots:
            try:
                key = root.resolve()
            except OSError:
                continue
            if key in seen:
                continue
            seen.add(key)
            for child in _candidate_dirs(root):
                doc = _parse_result(child / _RESULT_FILE, run_id)
                if doc is not None:
                    found.append((str(doc.get("start_time") or ""), child, doc))
        found.sort(key=lambda item: (item[0], item[1].name), reverse=True)
        listed = [_recorded_replay(d, doc) for _, d, doc in found[:MAX_LISTED_REPLAYS]]
        return listed, max(0, len(found) - MAX_LISTED_REPLAYS), None
    except Exception as exc:  # noqa: BLE001 -- reported to the user, never a 500
        return [], 0, _error_text(exc)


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
    recorded_replays_error: str | None = None


def _error_text(exc: BaseException) -> str:
    from novafabric.capture.secrets import redact_secrets_in_text  # noqa: PLC0415

    return redact_secrets_in_text(f"{type(exc).__name__}: {exc}")[:_MAX_ERROR_CHARS]


def _read_member(cdir: Path, name: str) -> str | None:
    """*name* as text, ``None`` when absent; bounded, never following a link.

    A regular file above the bound raises :class:`_OverLimitError` before it is
    opened; the bounded read then refuses a file that grew past it meanwhile, and
    an unusable member (a link, FIFO, directory) raises as ``nova replay`` does.
    """
    from novafabric._capsule_fs import read_required_capsule_member  # noqa: PLC0415

    try:
        st = os.lstat(cdir / name)
    except FileNotFoundError:
        return None
    if stat.S_ISREG(st.st_mode) and st.st_size > MAX_MEMBER_BYTES:
        raise _OverLimitError(
            OverLimit(member=name, size_bytes=st.st_size, max_bytes=MAX_MEMBER_BYTES)
        )
    return read_required_capsule_member(
        cdir / name, operation=_OPERATION, max_bytes=MAX_MEMBER_BYTES
    )


def _jsonl(text: str | None) -> list[Any]:
    """Records of a JSONL stream as the replay engine reads them (bad lines skipped)."""
    records: list[Any] = []
    for line in (text or "").splitlines():
        if line.strip():
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return records


def _current(cdir: Path) -> tuple[dict[str, Any] | None, str | None, OverLimit | None]:
    """:func:`assess` over the capsule exactly as ``assess_capsule`` runs it, bounded."""
    import yaml  # noqa: PLC0415

    from novafabric.replay._replayability_summary import assess  # noqa: PLC0415

    try:
        manifest = load_capsule_manifest(cdir)
        if not isinstance(manifest, dict):
            return None, "capsule.yaml is not a mapping", None
        policy_text = _read_member(cdir, _REPLAY_POLICY)
        policy = yaml.safe_load(policy_text) if policy_text else None
        summary = assess(
            manifest,
            _jsonl(_read_member(cdir, _MODEL_CALLS)),
            _jsonl(_read_member(cdir, _TOOL_CALLS)),
            replay_policy=policy if isinstance(policy, dict) else None,
        )
    except _OverLimitError as over:
        info = over.info
        return (
            None,
            f"{info.member} is {info.size_bytes} bytes, over the {info.max_bytes}-byte bound "
            "this view classifies; nothing was classified. Run `nova replay <capsule> "
            "--dry-run` for the full answer.",
            info,
        )
    except Exception as exc:  # noqa: BLE001 -- reported to the user, never a 500
        return None, _error_text(exc), None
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
        return None, "invalid", _error_text(exc)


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
) -> dict[str, Any]:
    """The response body for *run_id*, whose capsule is *cdir* (pure read).

    *replay_roots* are the directories searched for this run's replay results;
    by default ``$NOVAFABRIC_HOME/replays`` and the capsule's parent directory.
    """
    current, current_error, over_limit = _current(cdir)
    recorded, recorded_state, recorded_error = _recorded(cdir)
    roots = replay_roots if replay_roots is not None else [replays_root(), cdir.parent]
    replays, replays_not_listed, replays_error = recorded_replays(
        _capsule_run_id(run_id, cdir), roots
    )
    return ReplayabilityResponse(
        run_id=run_id,
        current=current,
        current_error=current_error,
        current_over_limit=over_limit,
        recorded=recorded,
        recorded_state=recorded_state,
        recorded_error=recorded_error,
        dashboard_modes=dict(DASHBOARD_STARTABLE_MODES),
        mode_access=mode_access(held_scope),
        recorded_replays=replays,
        recorded_replays_not_listed=replays_not_listed,
        recorded_replays_error=replays_error,
    ).model_dump(mode="json")


def build_replay_workspace_router(
    verify_token: Callable[..., Any],
    *,
    capsule_dir: Path,
    resolve_capsule: Callable[[str, Path], Path],
) -> APIRouter:
    """Router for ``GET /api/runs/{run_id}/replayability``.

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
    # A plain ``def``: FastAPI runs it in the threadpool, off the event loop.
    def get_replayability(run_id: str, request: Request) -> dict[str, Any]:
        from novafabric.serve.authz import held_credential  # noqa: PLC0415

        cdir = resolve_capsule(run_id, capsule_dir)
        held = held_credential(request)
        return replayability_view(run_id, cdir, held_scope=None if held is None else held.scope)

    return router
