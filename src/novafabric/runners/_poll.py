"""Jittered polling sleep for scheduler runners, and what their job runners share:
cancelling a job, checking that it ran in the submit directory, reading its logs.

Many concurrent runners polling the same scheduler API (Slurm ``sacct``, the
Kubernetes API, LSF ``bjobs``, PBS ``qstat``) on a fixed interval synchronise
into a thundering herd — every poll lands at the same instant and hammers the
control plane. Adding a small random jitter to each sleep decorrelates the
pollers without changing the average cadence.

The randomness is for load-spreading only, not security.
"""

from __future__ import annotations

import errno
import logging
import os
import random
import shlex
import stat
import subprocess
import time
from collections.abc import Callable, Collection
from pathlib import Path
from typing import Any

from novafabric.capture._output_tail import LOOKAHEAD_BYTES, note_stream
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
        exc,  # no output was read
        runner_metadata={**runner_metadata, **outcome, **_local._incomplete("stdout", "stderr")},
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


def _read_log(path: Path, stream: str) -> tuple[bytes, bool, str | None]:
    """The first :data:`~novafabric.runners._local.OUTPUT_CAP_BYTES` of a job log,
    whether that left something out, and why a log that is there was not read.

    A job writes as much as it likes to the shared filesystem; the same bound as
    the local runner's applies to what is read into memory and the capsule.

    The workload can write here too, so the log must be a regular file: a link is
    not followed into the capsule and a FIFO is not waited on. Only the last part of
    *path* is checked; an ``output_dir`` that is itself a link works.
    """
    cap = _local.OUTPUT_CAP_BYTES
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return b"", False, None
    except OSError as exc:
        linked = exc.errno == errno.ELOOP and os.path.islink(path)
        return b"", False, "it is a symbolic link" if linked else str(exc.strerror)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return b"", False, "it is not a regular file"
        with open(fd, "rb", closefd=False) as log:
            data = log.read(cap)
            dropped = os.fstat(fd).st_size - len(data)
            ahead = log.read(LOOKAHEAD_BYTES) if dropped > 0 else b""
    except OSError as exc:  # e.g. a stale handle on a shared filesystem
        return b"", False, str(exc.strerror)
    finally:
        os.close(fd)
    note_stream(stream, data, ahead, capped=dropped > 0, job_log_end=dropped <= len(ahead))
    if dropped > 0:
        data += (
            f"\n[novafabric] {dropped} byte(s) of {stream} not kept "
            f"(capture keeps the first {cap})\n"
        ).encode()
    return data, dropped > 0, None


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
        if all(os.path.lexists(p) for p in expected):
            break
        jittered_sleep(min(poll_interval, 1.0))
    return read_log_pair(
        stdout_path, stderr_path, metadata=metadata, lost_if_absent=expected
    )


def read_log_pair(
    stdout_path: Path,
    stderr_path: Path,
    *,
    metadata: dict[str, Any],
    lost_if_absent: tuple[Path, ...] = (),
) -> tuple[bytes, bytes]:
    """A job's stdout and stderr logs, capped; empty for one that is absent.

    *metadata* is told which logs did not fit the cap or could not be read; the
    returned stderr names each one that could not be read, and why. A log of
    *lost_if_absent* that is not there is lost output as well: a job that was
    cancelled, or has finished, may have written what never reached this host.
    """
    stdout, out_cut, out_unread = _read_log(stdout_path, "stdout")
    stderr, err_cut, err_unread = _read_log(stderr_path, "stderr")
    lost = (("stdout", out_cut or out_unread), ("stderr", err_cut or err_unread))
    _mark_incomplete(metadata, *(name for name, why in lost if why))
    for path, why in ((stdout_path, out_unread), (stderr_path, err_unread)):
        if why:
            stderr += (
                f"\n[novafabric] WARNING: job log not read, output not captured: "
                f"{path} ({why})\n"
            ).encode(errors="backslashreplace")
    missing = [p for p in lost_if_absent if not os.path.lexists(p)]
    if missing:
        _mark_incomplete(
            metadata, *("stdout" if p == stdout_path else "stderr" for p in missing)
        )
        # A name that is not UTF-8 is escaped here and above, never written raw: a
        # stderr that is not UTF-8 is scanned as a binary, by fewer masking rules.
        stderr += (
            f"\n[novafabric] WARNING: job log not found, output not captured: "
            f"{', '.join(map(str, missing))}\n"
        ).encode(errors="backslashreplace")
    return stdout, stderr


#: The file a job script leaves in the capsule when it ran nothing.
_NOT_RUN_MARKER = ".nova-not-run"

#: The job script's exit status then, and the runners' for a command never started.
NOT_RUN_EXIT = 127

NOT_RUN_ERROR = (
    "the job could not change to the submit directory on its compute node, "
    "so the command was not run; see stderr"
)


def enter_submit_dir(change: str, shown: str, capsule_dir: Path) -> str:
    """Job script lines that run *change* and end the job when it fails.

    A job that stays in another directory runs the command on other files and can
    succeed. *change* is the shell test that enters the submit directory, *shown* the
    shell word naming it; both are already quoted.
    """
    marker = shlex.quote(str(capsule_dir.absolute() / _NOT_RUN_MARKER))
    return (
        f"{change} || {{\n"
        "  printf '[novafabric] cannot change to the submit directory %s; "
        f"the command was not run\\n' {shown} >&2\n"
        f"  echo 1 > {marker} || :\n"
        f"  exit {NOT_RUN_EXIT}\n"
        "}"
    )


def command_not_run(capsule_dir: Path) -> bool:
    """Whether the job script reported that it ran nothing; its marker is removed.

    The workload can write the capsule directory, so only ask this about a job that
    failed: the marker then changes how a failure is worded, never whether it is one.
    """
    marker = capsule_dir / _NOT_RUN_MARKER
    found = os.path.lexists(marker)
    try:
        marker.unlink(missing_ok=True)  # not evidence: keep it out of the seal
    except OSError:
        pass
    return found
