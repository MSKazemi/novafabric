"""Jittered polling sleep for scheduler runners.

Many concurrent runners polling the same scheduler API (Slurm ``sacct``, the
Kubernetes API, LSF ``bjobs``, PBS ``qstat``) on a fixed interval synchronise
into a thundering herd — every poll lands at the same instant and hammers the
control plane. Adding a small random jitter to each sleep decorrelates the
pollers without changing the average cadence.

The randomness is for load-spreading only, not security.
"""

from __future__ import annotations

import logging
import os
import random
import time
from collections.abc import Callable, Collection
from pathlib import Path
from typing import Any

from novafabric.runners import _local
from novafabric.runners._types import attach_interrupted_result, interrupted_job_result

logger = logging.getLogger(__name__)

#: Polls after a cancel, to see the job leave the queue before the capsule is sealed.
CANCEL_SETTLE_POLLS = 6

#: Upper bound on the settle-poll interval after an interrupt: the user asked to stop.
INTERRUPT_SETTLE_INTERVAL_S = 1.0

# Fractional jitter applied to each poll interval (±15%).
_JITTER = 0.15


def jittered_sleep(poll_interval: float, *, jitter: float = _JITTER) -> None:
    """Sleep for ``poll_interval`` seconds ± up to ``jitter`` fraction.

    E.g. a 5 s interval with the default 0.15 jitter sleeps a uniformly-random
    duration in [4.25, 5.75] s. The mean stays at ``poll_interval``.
    """
    if poll_interval <= 0:
        return
    factor = 1.0 + random.uniform(-jitter, jitter)  # noqa: S311 — load-spread, not crypto
    time.sleep(poll_interval * factor)


def cancel_after_deadline(
    job_id: str,
    *,
    cancel: Callable[[str], None],
    query: Callable[[str], str | None],
    terminal: Collection[str],
    poll_interval: float,
) -> dict[str, Any]:
    """Cancel a job its runner's deadline gave up on; return what happened, for ``runner_metadata``.

    A timed-out job used to be abandoned: still queued or running on the shared
    filesystem, it went on writing into the capsule after it was sealed (review
    capture-runners-04). Fail-open — a cancel that fails is recorded
    (``cancelled: false`` + ``cancel_error``), never raised. After a successful
    cancel the state is polled up to :data:`CANCEL_SETTLE_POLLS` times (a bounded
    count, not a clock) until the scheduler reports a terminal state.
    """
    try:
        cancel(job_id)
    except Exception as exc:  # noqa: BLE001 — the timeout result must still be returned
        logger.warning("could not cancel job %s: %s", job_id, exc)
        return {"cancelled": False, "cancel_error": f"{type(exc).__name__}: {exc}"[:300]}
    state: str | None = None
    for _ in range(CANCEL_SETTLE_POLLS):
        try:
            state = query(job_id)
        except Exception:  # noqa: BLE001 — the cancel itself went through
            break
        if state in terminal:
            break
        jittered_sleep(poll_interval)
    return {"cancelled": True, "final_state_after_cancel": state}


def cancel_on_interrupt(
    exc: BaseException,
    job_id: str,
    *,
    cancel: Callable[[str], None],
    query: Callable[[str], str | None],
    terminal: Collection[str],
    poll_interval: float,
    runner_metadata: dict[str, Any],
    read_output: Callable[[], tuple[bytes, bytes]] | None = None,
) -> None:
    """Cancel the job an interruption (Ctrl-C, a forwarded SIGTERM) left behind.

    The runner's poll loop was the only thing watching the job; abandoning it left
    the job queued or running on the cluster, writing into a capsule nobody would
    finalise (review capture-runners-03). The job is cancelled fail-open like a
    timed-out one, with settle polls of at most :data:`INTERRUPT_SETTLE_INTERVAL_S`.
    Only when the scheduler then reports a terminal state is the collected result
    attached to *exc* (:func:`attach_interrupted_result`), so the orchestrator
    finalises the capsule as ``aborted``; a job that may still run gets nothing.
    The caller re-raises *exc* unchanged. A repeated interrupt during the cancel
    stops at once, attaching nothing.
    """
    try:
        outcome = cancel_after_deadline(
            job_id,
            cancel=cancel,
            query=query,
            terminal=terminal,
            poll_interval=min(poll_interval, INTERRUPT_SETTLE_INTERVAL_S),
        )
        if not outcome["cancelled"] or outcome.get("final_state_after_cancel") not in terminal:
            logger.warning(
                "interrupted capture: job %s may still be running (%s); "
                "the capsule is left unfinalised", job_id, outcome,
            )
            return
    except (KeyboardInterrupt, SystemExit):
        return
    stdout = stderr = b""
    if read_output is not None:
        try:
            stdout, stderr = read_output()
        except (Exception, KeyboardInterrupt):  # noqa: BLE001 — the job is stopped; logs are best-effort
            pass
    attach_interrupted_result(exc, interrupted_job_result(
        exc, stdout=stdout, stderr=stderr, runner_metadata={**runner_metadata, **outcome},
    ))


def _read_log(path: Path, stream: str) -> bytes:
    """The first :data:`~novafabric.runners._local.OUTPUT_CAP_BYTES` of a job log.

    A job writes as much as it likes to the shared filesystem; the same bound as
    the local runner's applies to what is read into memory and the capsule.
    """
    if not path.exists():
        return b""
    cap = _local.OUTPUT_CAP_BYTES
    with path.open("rb") as log:
        data = log.read(cap)
        dropped = os.fstat(log.fileno()).st_size - len(data)
    if dropped > 0:
        data += (
            f"\n[novafabric] {dropped} byte(s) of {stream} not kept "
            f"(capture keeps the first {cap})\n"
        ).encode()
    return data


#: Waits for a finished job's log files to show up on the submit host (an NFS
#: attribute cache, PBS copying them back after the job ends).
LOG_SETTLE_POLLS = 5


def read_finished_logs(
    stdout_path: Path,
    stderr_path: Path,
    *,
    poll_interval: float,
    metadata: dict[str, Any],
    require_stderr: bool = True,
) -> tuple[bytes, bytes]:
    """:func:`read_log_pair` for a job that left the queue, saying when a log is gone.

    A log file that never appears is lost output, not empty output: *metadata* gets
    ``output_capture: incomplete`` and the returned stderr names the file.
    """
    expected = (stdout_path, stderr_path) if require_stderr else (stdout_path,)
    for _ in range(LOG_SETTLE_POLLS):
        if all(p.exists() for p in expected):
            break
        jittered_sleep(min(poll_interval, 1.0))
    stdout, stderr = read_log_pair(stdout_path, stderr_path)
    missing = [str(p) for p in expected if not p.exists()]
    if missing:
        metadata["output_capture"] = "incomplete"
        stderr += (
            f"\n[novafabric] WARNING: job log not found, output not captured: "
            f"{', '.join(missing)}\n"
        ).encode()
    return stdout, stderr


def read_log_pair(stdout_path: Path, stderr_path: Path) -> tuple[bytes, bytes]:
    """A job's stdout and stderr logs, capped; empty for one that is absent."""
    return _read_log(stdout_path, "stdout"), _read_log(stderr_path, "stderr")
