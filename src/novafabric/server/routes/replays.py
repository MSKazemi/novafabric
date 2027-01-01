"""Replays resource — /v0/replays.

Implements:
  POST   /v0/replays                         schedule a replay job
  GET    /v0/replays/{replay_id}             get status
  DELETE /v0/replays/{replay_id}             cancel
  GET    /v0/replays/{replay_id}/events      SSE stream of replay progress

Job *state* is durable (ADR-0242: the shared :class:`~novafabric.jobs.JobStore`
under ``$NOVAFABRIC_HOME/jobs.db``), so a restart or a different ``--workers``
process reports correct status instead of 404 — the pre-ADR in-memory
``_JOBS`` dict lost every job on restart and was invisible to sibling
workers. SSE *progress events* remain in-process detail, kept for running
jobs and the most recently finished ones: after a restart, or once a finished
job's events are dropped, the stream replays no history, but the terminal
event is still emitted from durable state. Replay jobs are single-attempt
(re-running a half-finished replay automatically is not wanted); an
interrupted job therefore reads ``failed`` with an explicit interruption
error — visible, never silent.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import tempfile
import threading
import time
import uuid
from collections import deque
from contextvars import copy_context
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import Response, StreamingResponse
from starlette.concurrency import run_in_threadpool

from novafabric._capsule_fs import CapsuleRootChangedError, check_capsule_root_pins
from novafabric._safe_path import PathEscapeError, UnsafePathSegmentError, safe_child
from novafabric._stored_record import reading_stored_record
from novafabric.jobs import Job, JobNotFoundError, JobState, JobStore, StaleWorkerError
from novafabric.serve.console_read import job_for_reader
from novafabric.serve.event_ids import next_event_index
from novafabric.serve.refusal_text import path_refusal
from novafabric.serve.safe_errors import client_error_text
from novafabric.server.auth import AuthContext
from novafabric.server.capsule_store import capsule_is_there
from novafabric.server.deps import get_capsule_dir, get_db_path
from novafabric.server.errors import (
    BadRequestError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
)
from novafabric.server.rbac import Role, check_role, holds_role, require_role
from novafabric.server.read_limits import hold_run
from novafabric.server.resource_schemas import ReplayJob, ScheduleReplayRequest
from novafabric.server.route_audit import audited, note
from novafabric.server.run_hold import RUN_CHANGED, hold_run_directory
from novafabric.server.schemas import (
    ErrorEnvelope,
    answers,
    error_responses,
    request_body,
)
from novafabric.server.stream_recheck import guard_stream, run_bounded

router = APIRouter(prefix="/replays", tags=["replays"])
logger = logging.getLogger(__name__)

_KIND = "replay"
_OPERATION = "nova server replay"

# The thread running a replay renews its lease; once the process is gone the
# lease lapses and the job reads ``failed``.
_LEASE_SECONDS = 60.0
_HEARTBEAT_SECONDS = 10.0


class ReplaysBusyError(Exception):
    """503: as many replays as may run at once are running."""


# The event stream reads the job off the event loop (see stream_recheck), in threads of its
# own so that a stuck read cannot take those of the credential re-check. The time limit is
# above the jobs database's 30 s busy timeout: a locked database is still reported by SQLite,
# and the limit only ends a read that never returns.
_POLL_TIMEOUT_S = 35.0
_POLL_THREADS = 4
_poll_slots = threading.BoundedSemaphore(_POLL_THREADS)

# Progress events are in-process, bounded per job and in the number of finished
# jobs kept; the durable store carries state. One lock guards both structures.
_EVENTS: dict[str, list[dict[str, Any]]] = {}
_FINISHED: deque[str] = deque()  # finished jobs still in _EVENTS, oldest first
# Jobs whose runner is storing the final state and has not logged its last event yet.
_SETTLING: set[str] = set()
_EVENTS_LOCK = threading.Lock()
_MAX_EVENTS_PER_JOB = 1000
_MAX_FINISHED_EVENT_LOGS = 100

_ENDED = (JobState.SUCCEEDED, JobState.FAILED, JobState.CANCELLED)

# The id of the final event. A client echoes it, so any process can tell that it has the final
# state: after a restart, or on another worker, there is no log to count its events against.
_FINAL_ID = "end"

# Path-keyed cache: NOVAFABRIC_HOME can differ per process configuration (and
# per test); the store for a given db path is constructed once. Recovery
# (expired leases → visible failed state) runs then, and again whenever a job
# is read with a lapsed lease.
_stores: dict[Path, JobStore] = {}
_store_lock = threading.Lock()


def _jobs() -> JobStore:
    from novafabric.jobs.store import default_jobs_db_path

    path = default_jobs_db_path()
    with _store_lock:
        store = _stores.get(path)
        if store is None:
            store = JobStore(path)
            store.expire_leases()
            _stores[path] = store
        return store


def _current_job(replay_id: str) -> Job:
    """Read a job, recording a lapsed lease first.

    A lease can still be current when the restarted server opens the store, so
    recovery at construction alone leaves such a job ``running`` for good.
    """
    store = _jobs()
    job = store.get(replay_id)
    if job.state is JobState.RUNNING and (job.lease_expires_at or 0.0) < time.time():
        store.expire_leases()
        job = store.get(replay_id)
    return job


def _get_job(replay_id: str) -> Job:
    try:
        with reading_stored_record("the stored replay job", replay_id):
            job = _current_job(replay_id)
    except JobNotFoundError:
        raise NotFoundError(f"Replay '{replay_id}' not found.") from None
    if job.kind != _KIND:
        raise NotFoundError(f"Replay '{replay_id}' not found.")
    return job


def _run_slots(request: Request) -> threading.BoundedSemaphore:
    """One slot per replay that may run at once (``replays.max_concurrent``), per app.

    Created on first use. Only the event loop calls this and nothing awaits inside, so
    two requests cannot each create one.
    """
    slots: threading.BoundedSemaphore | None = getattr(request.app.state, "replay_slots", None)
    if slots is None:
        slots = threading.BoundedSemaphore(request.app.state.config.replays.max_concurrent)
        request.app.state.replay_slots = slots
    return slots


def _require_server_execution(request: Request, auth: AuthContext) -> None:
    """Gate the one mode that runs the capsule's recorded command on this host."""
    if not request.app.state.config.replays.allow_mocked:
        raise ForbiddenError(
            "mocked replay runs the command recorded in the capsule on the server host "
            "and is off. Set replays.allow_mocked (NOVAFABRIC_SERVER_REPLAYS_ALLOW_MOCKED) "
            "to allow it, or run `nova replay` where the command may run.",
            code="server_execution_disabled",
        )
    check_role(request, auth, Role.admin)


# ---------- schedule ----------


@router.post(
    "",
    status_code=202,
    response_model=None,
    openapi_extra=request_body(ScheduleReplayRequest),
    responses={
        **answers(202, ReplayJob, 400, 404, 409, 413),
        403: {
            "model": ErrorEnvelope,
            "description": "Role too low, or `mocked` mode while `replays.allow_mocked` is "
            "off (`server_execution_disabled`).",
        },
    },
)
@audited("schedule_replay", operation="POST /v0/replays")
async def schedule_replay(
    request: Request,
    body: dict[str, Any],
    capsule_dir: Annotated[Path, Depends(get_capsule_dir)] = None,  # type: ignore[assignment]
    db_path: Annotated[Path | None, Depends(get_db_path)] = None,
    _auth: Annotated[AuthContext, Depends(require_role(Role.writer))] = None,  # type: ignore[assignment]
) -> dict[str, Any]:
    run_id = body.get("run_id")
    mode = body.get("mode")
    if not run_id:
        raise BadRequestError("run_id is required")
    if not mode:
        raise BadRequestError("mode is required")
    valid_modes = {"forensic", "mocked", "dry_run"}
    if not isinstance(mode, str) or mode not in valid_modes:
        raise BadRequestError(f"mode must be one of {sorted(valid_modes)}")
    if mode == "mocked":
        _require_server_execution(request, _auth)
    note(mode=mode)

    # Verify the capsule exists. run_id must be one safe path segment: an
    # absolute or ``..`` value once named a directory outside the store.
    try:
        capsule_path = safe_child(capsule_dir, run_id, field="run_id")
    except (UnsafePathSegmentError, PathEscapeError) as exc:
        raise BadRequestError(path_refusal(exc, field="run_id")) from exc
    if not capsule_is_there(capsule_path, run_id):
        raise NotFoundError(f"Capsule '{run_id}' not found.")
    hold_run_directory(capsule_path)
    note(run_id=run_id)
    # The engine loads the run whole. Refused here, before a job exists.
    await run_in_threadpool(hold_run, capsule_path)

    # Read before acting: a failed role lookup must not answer 503 for a job that
    # exists, or a retry would schedule it twice.
    full = holds_role(request, _auth, Role.admin)

    slots = _run_slots(request)
    if not slots.acquire(blocking=False):
        raise ReplaysBusyError
    started = False  # True once a thread owns the slot and will give it back
    try:
        replay_id = str(uuid.uuid4())
        note(replay_id=replay_id)
        store = _jobs()
        store.enqueue(
            _KIND,
            {"run_id": run_id, "mode": mode, "capsule_dir": str(capsule_path)},
            max_attempts=1,
            job_id=replay_id,
        )

        # Claim immediately and execute in a background thread: the request-scoped
        # runner keeps the pre-ADR execution model while the state is durable.
        worker_id = f"replays-{uuid.uuid4().hex[:8]}"
        # misc-3-03: claim this request's own job, never "the oldest queued replay".
        claimed = store.claim_job(replay_id, worker_id, lease_seconds=_LEASE_SECONDS)
        if claimed is not None:
            # In this request's context, so that the hold of the run goes with the job.
            threading.Thread(
                target=copy_context().run,
                args=(
                    _run_in_slot, slots, replay_id, worker_id, capsule_path, mode,
                    request.app.state.config.secret_paths(),
                ),
                daemon=True,
            ).start()
            started = True
    finally:
        if not started:
            slots.release()

    return _summary_for(_get_job(replay_id), full=full)


# ---------- get ----------


@router.get("/{replay_id}", response_model=None, responses=answers(200, ReplayJob, 404, 422))
async def get_replay(
    request: Request,
    replay_id: str,
    _auth: Annotated[AuthContext, Depends(require_role(Role.reader))] = None,  # type: ignore[assignment]
) -> dict[str, Any]:
    return _summary_for(_get_job(replay_id), full=holds_role(request, _auth, Role.admin))


# ---------- cancel ----------


@router.delete(
    "/{replay_id}", response_model=None, responses=answers(200, ReplayJob, 404, 409, 422)
)
@audited(
    "cancel_replay", operation="DELETE /v0/replays/{replay_id}", takes_access_away=True
)
async def cancel_replay(
    request: Request,
    replay_id: str,
    _auth: Annotated[AuthContext, Depends(require_role(Role.writer))] = None,  # type: ignore[assignment]
) -> dict[str, Any]:
    note(replay_id=replay_id)
    job = _get_job(replay_id)
    if job.state in (JobState.SUCCEEDED, JobState.FAILED, JobState.CANCELLED):
        raise ConflictError(
            f"Replay '{replay_id}' is already in terminal state "
            f"'{_STATE_TO_API[job.state]}'."
        )
    full = holds_role(request, _auth, Role.admin)  # before acting, as in schedule_replay
    _jobs().cancel(replay_id)
    return _summary_for(_get_job(replay_id), full=full)


# ---------- SSE events ----------


@router.get(
    "/{replay_id}/events",
    response_model=None,
    response_class=StreamingResponse,
    responses={
        200: {
            "description": "Server-sent events, until the replay ends.",
            "content": {"text/event-stream": {"schema": {"type": "string"}}},
        },
        204: {
            "description": "The replay has ended and the client has its final event, or every "
            "numbered event: do not reconnect. `GET /v0/replays/{replay_id}` has the final "
            "state.",
        },
        **error_responses(404, 422),
    },
)
async def replay_events(
    request: Request,
    replay_id: str,
    last_event_id: Annotated[
        str | None,
        Query(
            alias="Last-Event-ID",
            description="Resume after this event id. It wins over the header of the same name.",
        ),
    ] = None,
    last_event_id_header: Annotated[
        str | None,
        Header(
            alias="Last-Event-ID",
            description="Resume after this event id; a standard event-stream client sends it when "
            "it reconnects. An id this stream did not send starts it from the first event.",
        ),
    ] = None,
    _auth: Annotated[AuthContext, Depends(require_role(Role.reader))] = None,  # type: ignore[assignment]
) -> Response:
    """Replay progress. The stream ends if the credential stops being accepted.

    Progress events are numbered with `id`. The last event names the final state
    (`completed`, `failed` or `cancelled`) and has the `id` `end`. A standard
    client reconnects whenever a stream ends: resuming a finished replay after
    `end`, or after its last numbered event, is answered 204, which stops it.
    """
    job = _get_job(replay_id)  # validates existence
    resume_at = next_event_index(
        last_event_id if last_event_id is not None else last_event_id_header
    )
    # Either place: a client that put a resume point in the URL reports `end` in the header.
    has_final = _FINAL_ID in (last_event_id, last_event_id_header)
    if job.state in _ENDED and (has_final or _has_every_event(replay_id, resume_at)):
        return Response(status_code=204, headers={"Cache-Control": "no-cache"})
    full = holds_role(request, _auth, Role.admin)

    async def event_generator() -> Any:
        from_idx = resume_at
        resuming = True
        max_polls = 300  # safety bound (~30 s at 100 ms intervals)
        polls = 0
        while polls < max_polls:
            try:
                job = await asyncio.wait_for(
                    run_bounded(
                        lambda: _current_job(replay_id), slots=_poll_slots, name="replay-poll"
                    ),
                    timeout=_POLL_TIMEOUT_S,
                )
            except JobNotFoundError:
                break
            # OSError covers the time limit, ValueError a stored job that does not parse.
            except (sqlite3.Error, OSError, ValueError) as exc:
                # The response has started: raising now would only break the connection.
                logger.warning(
                    "replay %s: ending the event stream, jobs database unreadable (%s)",
                    replay_id,
                    type(exc).__name__,
                )
                break

            with _EVENTS_LOCK:
                events = list(_EVENTS.get(replay_id, ()))
                # One lock hold with the copy: not settling means the copy is whole.
                settling = replay_id in _SETTLING
            if resuming and from_idx > len(events):
                # Not an id of this log: a restarted server, or another one, sent it.
                from_idx = 0
            resuming = False
            for i, event in enumerate(events[from_idx:], start=from_idx):
                data = json.dumps(event if full else _event_for_reader(event))
                yield f"id: {i}\ndata: {data}\n\n"
                from_idx = i + 1

            if job.state in _ENDED and not settling:
                terminal_data = json.dumps(
                    {"event": _STATE_TO_API[job.state], "replay_id": replay_id}
                )
                yield f"id: {_FINAL_ID}\ndata: {terminal_data}\n\n"
                break

            await asyncio.sleep(0.1)
            polls += 1

    return StreamingResponse(
        guard_stream(request, event_generator(), Role.reader),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ---------- background job runner ----------


def _withhold_masking_detail(replay_id: str, report: dict[str, Any]) -> None:
    """A masking refusal names the server's config file and modules: that goes to the
    server log, and readers of the job get the fact alone."""
    from novafabric.replay._engine import MASKING_ERROR_TYPE

    error = report.get("error")
    if isinstance(error, dict) and error.get("type") == MASKING_ERROR_TYPE:
        logger.warning("replay %s: %s", replay_id, error.get("message"))
        report["error"] = {
            "type": MASKING_ERROR_TYPE,
            "message": "Masking pipeline error (fail-closed): see the server log",
        }


def _push_event(replay_id: str, event_type: str, data: dict[str, Any]) -> None:
    with _EVENTS_LOCK:
        events = _EVENTS.setdefault(replay_id, [])
        if len(events) < _MAX_EVENTS_PER_JOB:
            events.append({"event": event_type, **data})


def _has_every_event(replay_id: str, resume_at: int) -> bool:
    """Whether a client resuming at *resume_at* has all of a log that grows no more.

    The job's state is stored before its last event is logged, so an ended job alone
    does not say that; a retired log does. A stream on a settling job waits for it.
    """
    with _EVENTS_LOCK:
        events = _EVENTS.get(replay_id)
        return bool(events) and replay_id in _FINISHED and resume_at == len(events or ())


def _settle_events(replay_id: str) -> None:
    """Keep streams open over the final state write, until the log is retired.

    Called before that write: a reader must not see the ended job without the mark.
    """
    with _EVENTS_LOCK:
        _SETTLING.add(replay_id)


def _retire_events(replay_id: str) -> None:
    """Count *replay_id* as finished and drop the oldest finished event logs."""
    with _EVENTS_LOCK:
        _SETTLING.discard(replay_id)
        _FINISHED.append(replay_id)
        while len(_FINISHED) > _MAX_FINISHED_EVENT_LOGS:
            _EVENTS.pop(_FINISHED.popleft(), None)


def _keep_lease(replay_id: str, worker_id: str, done: threading.Event) -> None:
    """Renew the job's lease until *done*, or until the job is no longer ours."""
    while not done.wait(_HEARTBEAT_SECONDS):
        try:
            if not _jobs().heartbeat(replay_id, worker_id, lease_seconds=_LEASE_SECONDS):
                return
        except Exception:  # noqa: BLE001 — a failed renewal is retried on the next beat
            logger.warning("replay %s: lease renewal failed", replay_id, exc_info=True)


def _abort_text(report: dict[str, Any]) -> str:
    """The job error for an aborted replay, from the (already filtered) report."""
    error = report.get("error")
    if not isinstance(error, dict):
        return "replay aborted"
    return f"replay aborted: {error.get('type')}: {error.get('message')}"


def _run_changed() -> bool:
    try:
        check_capsule_root_pins(operation=_OPERATION)
    except CapsuleRootChangedError:
        return True
    return False


def _run_in_slot(
    slots: threading.BoundedSemaphore,
    replay_id: str,
    worker_id: str,
    capsule_path: Path,
    mode: str,
    protected: tuple[Path, ...],
) -> None:
    """Run the job, then give its slot back."""
    try:
        _run_replay_job(replay_id, worker_id, capsule_path, mode, protected)
    finally:
        slots.release()


def _run_replay_job(
    replay_id: str,
    worker_id: str,
    capsule_path: Path,
    mode: str,
    protected: tuple[Path, ...] = (),
) -> None:
    """Execute the replay; terminal state goes through the guarded store write,
    so a job cancelled meanwhile keeps ``cancelled`` and this thread's late
    result is dropped (StaleWorkerError) instead of resurrecting the job."""

    _push_event(replay_id, "progress", {"message": f"Starting {mode} replay…"})

    done = threading.Event()
    threading.Thread(
        target=_keep_lease, args=(replay_id, worker_id, done), daemon=True
    ).start()
    try:
        from novafabric.replay._engine import ReplayEngine
        from novafabric.replay._flags import ReplayFlags
        from novafabric.replay._replayability import entry_files_unread

        # "dry_run" is `nova replay --dry-run`: the mocked checks, nothing run.
        # A mocked run that executes the capsule's command runs in the same
        # hermetic sandbox as `nova replay --hermetic`; where none can start the
        # engine refuses it (status aborted, nothing run), never runs it bare.
        flags = (
            ReplayFlags(mode="mocked", dry_run=True) if mode == "dry_run"
            else ReplayFlags(mode="mocked", hermetic=True) if mode == "mocked"
            else ReplayFlags(mode=mode)  # type: ignore[arg-type]
        )
        # A new empty directory per job: the server's own working directory holds
        # its data and is never the replayed command's.
        with tempfile.TemporaryDirectory(
            prefix="nf_server_replay_", ignore_cleanup_errors=True
        ) as work:
            engine = ReplayEngine(
                capsule_dir=capsule_path,
                flags=flags,
                base_dir=capsule_path.parent,
                # Resolved: the sandbox's root holds real paths, not the links to them.
                work_dir=Path(work).resolve(),
                protected_paths=protected,
                evaluate_regex_schemas=False,  # never match a capsule's regex in-process
            )
            # The caller learns nothing about server files from the capsule's claims.
            with entry_files_unread():
                result = engine.run()
        check_capsule_root_pins(operation=_OPERATION)  # no report of another directory
        if hasattr(result, "model_dump"):
            report = result.model_dump(mode="json")
        else:  # pragma: no cover
            report = dict(result.__dict__)
        _withhold_masking_detail(replay_id, report)

        _push_event(replay_id, "progress", {"message": "Replay complete.", "result": report})
        # An aborted replay was refused or cut short: the job must not read as
        # completed to a caller that checks the status alone.
        aborted = report.get("status") == "aborted"
        _settle_events(replay_id)
        try:
            if aborted:
                _jobs().fail(replay_id, worker_id, _abort_text(report), {"report": report})
            else:
                _jobs().finish(replay_id, worker_id, {"report": report})
        except StaleWorkerError:  # cancelled meanwhile — keep cancelled
            return
        _push_event(
            replay_id,
            "failed" if aborted else "completed",
            {"replay_id": replay_id, "result": report},
        )

    except Exception as exc:  # noqa: BLE001  # pragma: no cover
        err_msg = RUN_CHANGED if _run_changed() else client_error_text(exc, where="replay")
        _push_event(replay_id, "error", {"message": err_msg})
        _settle_events(replay_id)
        try:
            _jobs().fail(replay_id, worker_id, err_msg)
        except StaleWorkerError:
            return

    finally:
        done.set()
        _retire_events(replay_id)


# ---------- helpers ----------

# Public API vocabulary is unchanged from the pre-ADR contract.
_STATE_TO_API = {
    JobState.QUEUED: "pending",
    JobState.RUNNING: "running",
    JobState.SUCCEEDED: "completed",
    JobState.FAILED: "failed",
    JobState.CANCELLED: "cancelled",
}


def _job_summary(job: Job) -> dict[str, Any]:
    return {
        "replay_id": job.job_id,
        "run_id": job.payload.get("run_id"),
        "mode": job.payload.get("mode"),
        "status": _STATE_TO_API[job.state],
        "created_at": job.created_at,
        "finished_at": job.finished_at,
        "error": job.error,
    }


def _summary_for(job: Job, *, full: bool) -> dict[str, Any]:
    """The job as a caller gets it: the run's own text is for ``admin`` alone
    (*full*), as in the console read ``jobs.status``."""
    summary = _job_summary(job)
    if full:
        return summary
    shown: dict[str, Any] = job_for_reader(summary)
    return shown


def _event_for_reader(event: dict[str, Any]) -> dict[str, Any]:
    """A progress event below ``admin``: its report under the same rule. A copy,
    since every stream reads the one log."""
    report = event.get("result")
    if not isinstance(report, dict):
        return event
    shown = job_for_reader({"error": None, "result": {"report": report}})
    return {**event, "result": shown["result"]["report"]}
