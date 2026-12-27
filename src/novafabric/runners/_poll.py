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
import subprocess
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


#: How long a runner waits for a batch job when nothing says how long it may take.
DEFAULT_WAIT_S = 3600.0


#: How long a job's state may stay unreadable, poll after poll, before the wait ends.
#: With an unlimited time limit there is no deadline, so this is what ends the wait
#: for a job the scheduler no longer reports.
UNKNOWN_STATE_LIMIT_S = DEFAULT_WAIT_S


def wait_timeout_s(timeout_s: float | None, requested_s: float | None) -> float:
    """How long to wait for a batch job before cancelling it.

    An explicit ``--timeout`` is the deadline. Without one, a time limit the user
    asked the scheduler for extends the default, which then covers the queue wait:
    a job must not be cancelled inside the time it was granted.
    """
    if timeout_s is not None:
        return timeout_s
    return DEFAULT_WAIT_S + (requested_s or 0.0)


def _clock_s(text: str, units: tuple[int, ...]) -> float | None:
    """Seconds in colon-separated *text* whose fields count *units*; else ``None``."""
    fields = text.split(":")
    if len(fields) != len(units) or not all(f.strip().isdigit() for f in fields):
        return None
    return float(sum(int(f) * unit for f, unit in zip(fields, units, strict=True)))


def slurm_time_s(text: str) -> float | None:
    """A Slurm ``--time`` in seconds: ``M``, ``M:S``, ``H:M:S``, ``D-H[:M[:S]]``.

    ``inf`` for no limit, ``None`` for a value this cannot read.
    """
    text = text.strip().lower()
    if text in ("unlimited", "infinite", "-1", "0"):
        return float("inf")
    days, dash, rest = text.rpartition("-")
    if dash:
        clock = _clock_s(rest, (3600, 60, 1)[: rest.count(":") + 1])
        return int(days) * 86400 + clock if days.isdigit() and clock is not None else None
    by_count: dict[int, tuple[int, ...]] = {0: (60,), 1: (60, 1), 2: (3600, 60, 1)}
    return _clock_s(text, by_count.get(text.count(":"), ()))


def lsf_walltime_s(text: str) -> float | None:
    """An LSF ``-W`` limit, ``[H:]M[/host]``, in seconds; ``None`` if unreadable."""
    text = text.partition("/")[0]
    return _clock_s(text, (3600, 60) if ":" in text else (60,))


def pbs_walltime_s(text: str) -> float | None:
    """A PBS walltime, ``[[H:]M:]S``, in seconds; ``None`` if unreadable."""
    return _clock_s(text, (3600, 60, 1)[-(text.count(":") + 1) :])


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


def cancel_unconfirmed(
    job_name: str,
    *,
    find_argv: list[str],
    env: dict[str, str] | None,
    cancel: Callable[[str], None],
    query: Callable[[str], str | None],
    terminal: Collection[str],
) -> dict[str, Any]:
    """Cancel the job a submit that never returned an id may have created; the outcome.

    *find_argv* lists the ids of the jobs named *job_name*. ``cancelled`` is true
    only for a job that was seen and cancelled: an empty queue does not show that
    the scheduler will not still accept it.
    """
    try:
        found = subprocess.run(find_argv, capture_output=True, timeout=10, env=env)
    except (subprocess.TimeoutExpired, OSError) as exc:
        return {"cancelled": False, "cancel_error": f"{type(exc).__name__}: {exc}"[:300]}
    ids = found.stdout.decode(errors="replace").split()
    if found.returncode != 0 or len(ids) != 1 or not ids[0][0].isdigit():
        tool = os.path.basename(find_argv[0])
        return {"cancelled": False, "cancel_error": f"{tool} showed no job {job_name}"}
    return {"job_id": ids[0], **cancel_after_deadline(
        ids[0], cancel=cancel, query=query, terminal=terminal, poll_interval=1.0,
    )}


def cancel_submit_on_interrupt(
    exc: BaseException,
    cancel_submitted: Callable[[], dict[str, Any]],
    *,
    terminal: Collection[str],
    runner_metadata: dict[str, Any],
) -> None:
    """:func:`cancel_on_interrupt` for an interruption during the submit itself.

    The client may have been killed after the scheduler took the job, so there
    is no id yet. As there, the result is attached to *exc* only when the job is
    then seen in a terminal state; otherwise the user is told it may be running.
    """
    try:
        outcome = cancel_submitted()
    except (KeyboardInterrupt, SystemExit):
        return
    if not outcome["cancelled"] or outcome.get("final_state_after_cancel") not in terminal:
        logger.warning(
            "interrupted during submit: a job may have been submitted and may still "
            "be running (%s); the capsule is left unfinalised", {**runner_metadata, **outcome},
        )
        return
    attach_interrupted_result(exc, interrupted_job_result(
        exc, runner_metadata={**runner_metadata, **outcome},
    ))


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
    lost = read_output is None
    if read_output is not None:
        try:
            stdout, stderr = read_output()
        except (Exception, KeyboardInterrupt):  # noqa: BLE001 — the job is stopped; logs are best-effort
            lost = True
    if lost:
        _mark_incomplete(runner_metadata, "stdout", "stderr")
    attach_interrupted_result(exc, interrupted_job_result(
        exc, stdout=stdout, stderr=stderr, runner_metadata={**runner_metadata, **outcome},
    ))


def _mark_incomplete(metadata: dict[str, Any], *streams: str) -> None:
    """Add *streams* to the ones *metadata* says are incomplete."""
    named = dict.fromkeys((*metadata.get("incomplete_streams", ()), *streams))
    metadata.update(_local._incomplete(*named))


def _read_log(path: Path, stream: str) -> tuple[bytes, bool]:
    """The first :data:`~novafabric.runners._local.OUTPUT_CAP_BYTES` of a job log, and
    whether that left something out.

    A job writes as much as it likes to the shared filesystem; the same bound as
    the local runner's applies to what is read into memory and the capsule.
    """
    if not path.exists():
        return b"", False
    cap = _local.OUTPUT_CAP_BYTES
    with path.open("rb") as log:
        data = log.read(cap)
        dropped = os.fstat(log.fileno()).st_size - len(data)
    if dropped > 0:
        data += (
            f"\n[novafabric] {dropped} byte(s) of {stream} not kept "
            f"(capture keeps the first {cap})\n"
        ).encode()
    return data, dropped > 0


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
    stdout, stderr = read_log_pair(stdout_path, stderr_path, metadata=metadata)
    missing = [str(p) for p in expected if not p.exists()]
    if missing:
        _mark_incomplete(
            metadata,
            *("stdout" if p == str(stdout_path) else "stderr" for p in missing),
        )
        stderr += (
            f"\n[novafabric] WARNING: job log not found, output not captured: "
            f"{', '.join(missing)}\n"
        ).encode()
    return stdout, stderr


def read_log_pair(
    stdout_path: Path, stderr_path: Path, *, metadata: dict[str, Any]
) -> tuple[bytes, bytes]:
    """A job's stdout and stderr logs, capped; empty for one that is absent.

    *metadata* is told which logs did not fit the cap.
    """
    stdout, out_cut = _read_log(stdout_path, "stdout")
    stderr, err_cut = _read_log(stderr_path, "stderr")
    _mark_incomplete(
        metadata, *(name for name, cut in (("stdout", out_cut), ("stderr", err_cut)) if cut)
    )
    return stdout, stderr
