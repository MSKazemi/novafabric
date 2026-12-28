"""Local-process runner (Runners.1).

The default runner — preserves all behavior that ``CaptureOrchestrator``
had inline before ADR-0025. This is *not* a behavior change: the previous
``_run_subprocess`` method is moved here, and the orchestrator now
delegates to a ``LocalRunner`` instance.

Concrete runners for Docker / Kubernetes / SLURM live in sibling files
(Runners.2 / .3 / .4) and satisfy the same :class:`RunnerSpec` protocol.
"""
from __future__ import annotations

import logging
import os
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from importlib import resources
from pathlib import Path
from types import FrameType
from typing import Any

from novafabric.capture._output_tail import LOOKAHEAD_BYTES, note_stream
from novafabric.capture._run_lock import record_group
from novafabric.runners._sitecustomize import HOOK_LOADER as _HOOK_LOADER
from novafabric.runners._types import (
    RunnerJobResult,
    RunnerJobSpec,
    attach_interrupted_result,
    interrupted_job_result,
)

logger = logging.getLogger(__name__)

#: Name of the stdlib-only child observer's copy beside the hook loader.
_CHILD_OBSERVER_MODULE = "_nf_child_observer"


def write_capture_site(site_dir: Path) -> None:
    """Write the capture ``sitecustomize.py`` and the child observer it loads for
    stripped-environment Python children (``replay/_child_observer.py``'s own
    source, stdlib only). Inert in a process without the capture variables."""
    (site_dir / "sitecustomize.py").write_text(_HOOK_LOADER)
    source = (
        resources.files("novafabric").joinpath("replay", "_child_observer.py")
        .read_text(encoding="utf-8")
    )
    (site_dir / f"{_CHILD_OBSERVER_MODULE}.py").write_text(source, encoding="utf-8")


#: Wall-clock deadline when the caller passes none (``nova capture`` without
#: ``--timeout``; the GitHub Action's empty ``timeout`` input).
DEFAULT_TIMEOUT_S = 600.0

#: Seconds an interrupted workload gets to exit after the forwarded signal, before SIGKILL.
INTERRUPT_GRACE_S = 10.0
_DRAIN_TIMEOUT_S = 5.0
#: Longest single wait between checks for a recorded signal; see :func:`_wait_for_exit`.
_SIGNAL_POLL_S = 0.25
#: Seconds to wait for the workload's exit status after SIGKILL; see :func:`_reap`.
_REAP_TIMEOUT_S = 5.0
#: Bytes of each of stdout and stderr kept in memory (and in the capsule); the rest
#: is read and counted, never buffered (review capture-runners-10).
OUTPUT_CAP_BYTES = 64 * 1024 * 1024
_READ_CHUNK = 64 * 1024


class _Drain:
    """Read one workload pipe on a daemon thread into a bounded buffer.

    The runner waits for the workload to *exit*, not for its pipes to close: a
    detached child (``setsid``, a double-forked server) inherits them and may hold
    them open for its whole life. Reading continues in the background so the
    workload never blocks on a full pipe; what was read by the time the runner
    stops waiting is the captured output.
    """

    def __init__(self, pipe: Any, name: str) -> None:
        self.name = name
        # A private duplicate: once the Popen object closes its pipe the number may
        # be reused, and this thread must never read some other file. The thread
        # closes it at EOF.
        self._fd = os.dup(pipe.fileno())
        self._buf = bytearray()
        #: What followed the cap; never stored (``capture/_output_tail.py``).
        self._ahead = bytearray()
        self.dropped = 0
        #: Set by :meth:`collect`: a process still held the pipe.
        self.held = False
        self.failed = False
        self._lock = threading.Lock()
        self._thread = threading.Thread(target=self._run, name=f"nf-drain-{name}", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        try:
            while True:
                chunk = os.read(self._fd, _READ_CHUNK)
                if not chunk:
                    return
                with self._lock:
                    keep = max(0, OUTPUT_CAP_BYTES - len(self._buf))
                    self._buf += chunk[:keep]
                    self.dropped += len(chunk) - min(keep, len(chunk))
                    if keep < len(chunk):
                        self._ahead += chunk[keep : keep + LOOKAHEAD_BYTES - len(self._ahead)]
        except OSError:
            self.failed = True
        finally:
            os.close(self._fd)

    def collect(
        self, grace: float, check: Callable[[], None] | None = None
    ) -> tuple[bytes, bool]:
        """``(output, complete)``: complete is False when a process still holds the pipe.

        *check* runs between short waits, so a signal recorded meanwhile ends the
        wait (it raises) instead of waiting out *grace*.
        """
        deadline = time.monotonic() + grace
        while self._thread.is_alive():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            self._thread.join(min(remaining, _SIGNAL_POLL_S))
            if check is not None:
                check()
        self.held = self._thread.is_alive()  # read first: what follows is its output
        with self._lock:
            data = bytes(self._buf)
            note_stream(self.name, data, bytes(self._ahead), capped=self.dropped > 0,
                        failed=self.failed)
            if self.dropped:
                data += (
                    f"\n[novafabric] {self.dropped} byte(s) of {self.name} not kept "
                    f"(capture keeps the first {OUTPUT_CAP_BYTES})\n"
                ).encode()
        return data, not self._thread.is_alive()


def _incomplete(*streams: str) -> dict[str, Any]:
    """``runner_metadata`` saying that *streams* may lack output; empty for none."""
    if not streams:
        return {}
    return {"output_capture": "incomplete", "incomplete_streams": list(streams)}


def _collect(
    drains: tuple[_Drain, _Drain], grace: float, check: Callable[[], None] | None = None
) -> tuple[bytes, bytes, dict[str, Any]]:
    """Both streams, a note when output may be incomplete, and what was lost.

    The last item is ``runner_metadata``: the truncation counts, and
    :func:`_incomplete` for a stream that was capped, still held or not read to its end.
    """
    stdout, out_done = drains[0].collect(grace, check)
    stderr, err_done = drains[1].collect(grace if out_done else 0.0, check)
    if not (out_done and err_done):
        stderr += (
            b"\n[novafabric] a process that outlived the workload still holds its output "
            b"open; output written after the workload exited is not captured\n"
        )
    metadata: dict[str, Any] = {
        f"{d.name}_truncated_bytes": d.dropped for d in drains if d.dropped
    }
    metadata.update(_incomplete(*(d.name for d in drains if d.dropped or d.held or d.failed)))
    return stdout, stderr, metadata

#: Signals that end ``nova capture`` and are forwarded to the workload's process group.
#: SIGQUIT (Ctrl-\\) is one: the workload has its own session, so the terminal does not
#: reach it, and it ran on when the default action killed ``nova capture``.
_FORWARDED_SIGNALS = tuple(
    sig for name in ("SIGTERM", "SIGHUP", "SIGQUIT") if (sig := getattr(signal, name, None))
)


def _signal_group(pgid: int, sig: int) -> None:
    try:
        os.killpg(pgid, sig)
    except (ProcessLookupError, PermissionError):
        pass


def _reap(proc: subprocess.Popen[bytes]) -> None:
    """Collect the exit status of a workload sent SIGKILL, waiting at most :data:`_REAP_TIMEOUT_S`.

    A SIGKILLed process normally goes in milliseconds. One stuck in an
    uninterruptible kernel wait (a hung network filesystem) goes only when that
    wait ends, and ``nova capture`` does not wait for it.
    """
    try:
        proc.wait(timeout=_REAP_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        logger.warning(
            "workload pid %d still running %.0f s after SIGKILL; not waiting for it",
            proc.pid,
            _REAP_TIMEOUT_S,
        )


def _stop_group(
    proc: subprocess.Popen[bytes], pgid: int, first: int, target: _ForwardTarget
) -> None:
    """Send *first* to the workload's group, wait :data:`INTERRUPT_GRACE_S`, then SIGKILL.

    A second Ctrl-C (:attr:`_ForwardTarget.escape`) cuts the grace period short: the
    group is SIGKILLed at once and :class:`KeyboardInterrupt` ends the capture
    without finalising it.
    """
    _signal_group(pgid, first)
    deadline = time.monotonic() + INTERRUPT_GRACE_S
    while proc.returncode is None and not target.escape:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            proc.wait(timeout=min(remaining, _SIGNAL_POLL_S))
        except subprocess.TimeoutExpired:
            pass
    # The leader if it is still running, and descendants that outlived it: all
    # share its group.
    _signal_group(pgid, signal.SIGKILL)
    _reap(proc)
    target.check_escape()


def _interrupted(
    drains: tuple[_Drain, _Drain], exc: BaseException, target: _ForwardTarget
) -> RunnerJobResult:
    """What an interrupted, already stopped workload left behind."""
    try:
        # The group is dead, so the pipes are at EOF; the bound covers a
        # descendant that escaped the group and still holds one open.
        stdout, stderr, metadata = _collect(drains, _DRAIN_TIMEOUT_S, target.check_escape)
    except (Exception, KeyboardInterrupt):
        # A repeated Ctrl-C here is the same request as the first: stop.
        stdout, stderr, metadata = b"", b"", _incomplete("stdout", "stderr")
    return interrupted_job_result(exc, stdout=stdout, stderr=stderr, runner_metadata=metadata)


class _ForwardTarget:
    """The process group :func:`_forward_termination` forwards to, once it exists."""

    def __init__(self) -> None:
        self.pgid: int | None = None
        #: The first SIGTERM, SIGHUP or SIGINT ``nova capture`` received, if any.
        self.received: int | None = None
        #: A Ctrl-C arrived after :attr:`received`: stop waiting, kill the group, end.
        self.escape = False

    def attach(self, pgid: int) -> None:
        """Start forwarding to *pgid*; deliver a signal that arrived before it existed."""
        self.pgid = pgid
        received = self.received
        if received is not None and received in _FORWARDED_SIGNALS:
            _signal_group(pgid, received)  # SIGINT reaches the group via _stop_group
        self.check()

    def check(self) -> None:
        """End the capture once a signal has arrived.

        Ctrl-C (SIGINT) raises :class:`KeyboardInterrupt`, as Python's default
        handler would; SIGTERM/SIGHUP exit ``128 + signum``.
        """
        if self.received is None:
            return
        if self.received == signal.SIGINT:
            raise KeyboardInterrupt
        raise SystemExit(128 + self.received)

    def check_escape(self) -> None:
        """Raise :class:`KeyboardInterrupt` once a second Ctrl-C has arrived."""
        if self.escape:
            raise KeyboardInterrupt


@contextmanager
def _forward_termination() -> Iterator[_ForwardTarget]:
    """While the workload runs, SIGTERM/SIGHUP to ``nova capture`` reach the workload too,
    and Ctrl-C is acted on outside the standard library.

    The workload runs in its own session (so a timeout can kill its whole tree), so
    signals sent to ``nova capture`` — a scheduler's SIGTERM, ``kill``, a closing
    terminal — never reached it: ``nova capture`` died and the workload ran on,
    unsupervised, writing into a capsule nothing would finalise (review
    capture-runners-03). The handler forwards the signal and records it; the
    supervisor notices it (:meth:`_ForwardTarget.check`), ends the capture with
    ``128 + signum`` and waits out the grace period. Signal handlers can be set only
    on the main thread; elsewhere this is a no-op.

    The handlers never raise for the first signal. A Python signal handler runs
    between any two bytecodes of the main thread, and an exception raised there
    once landed just after ``Popen.wait`` had taken the Popen's internal wait lock
    and before the ``try`` that releases it: the lock stayed held, so the
    grace-period wait could never reap the workload and ``nova capture`` hung after
    forwarding the signal. The exception is now raised by the supervisor, outside
    the standard library.

    Ctrl-C takes the same route while Python's default SIGINT handler is in place
    (an ignored or custom SIGINT handler is left alone): the first Ctrl-C is only
    recorded, :meth:`_ForwardTarget.check` raises :class:`KeyboardInterrupt`, and
    :meth:`LocalRunner._supervise` sends SIGINT to the workload's group as before
    (``nova capture`` exits 130). A Ctrl-C after any recorded signal sets
    :attr:`_ForwardTarget.escape`: the grace-period wait is abandoned, the group is
    SIGKILLed and the capture ends without being finalised. That second Ctrl-C
    also puts the default handler back, so a third one raises at once.

    A signal recorded but never acted on by the time the workload's result is
    ready (it arrived after the last check) still ends the capture: leaving the
    ``with`` block raises it, as the handler itself once did.

    The handler is installed *before* the workload is spawned: installed after
    ``Popen`` returned, a signal landing in between killed ``nova capture`` outright
    and orphaned the workload. A signal that arrives before the group exists is
    held and delivered by :meth:`_ForwardTarget.attach`.

    A SIGTERM or SIGHUP that ``nova capture`` was started with *ignored* is left
    ignored (as an ignored SIGINT is): ``nohup`` ignores SIGHUP precisely so a closing
    terminal does not end the run, and the workload inherits the same disposition.
    """
    target = _ForwardTarget()
    if threading.current_thread() is not threading.main_thread():
        yield target
        return

    def forward(signum: int, _frame: FrameType | None) -> None:
        # Record and forward only: never raise here (see the docstring).
        if target.received is None:
            target.received = signum
        if target.pgid is not None:  # no workload yet: attach() delivers it
            _signal_group(target.pgid, signum)

    def interrupt(signum: int, _frame: FrameType | None) -> None:
        if target.received is None:
            target.received = signum  # the supervisor raises KeyboardInterrupt
            return
        target.escape = True  # a second Ctrl-C: the supervisor kills the group and ends
        signal.signal(signal.SIGINT, signal.default_int_handler)  # a third raises at once

    # A signal ``nova capture`` was started with ignored stays ignored, and the
    # workload inherits that: ``nohup nova capture ...`` ignores SIGHUP so the run
    # survives a closed terminal, and forwarding it killed the workload anyway.
    previous = {
        sig: signal.signal(sig, forward)
        for sig in _FORWARDED_SIGNALS
        if signal.getsignal(sig) is not signal.SIG_IGN
    }
    if signal.getsignal(signal.SIGINT) is signal.default_int_handler:
        previous[signal.SIGINT] = signal.signal(signal.SIGINT, interrupt)
    try:
        yield target
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
    target.check()  # reached only when the body ended normally


def _wait_for_exit(proc: subprocess.Popen[bytes], target: _ForwardTarget, timeout: float) -> None:
    """Wait up to *timeout* seconds for the workload to exit, ending early on a forwarded signal.

    Waits in short slices so a signal recorded by :func:`_forward_termination` is
    acted on within :data:`_SIGNAL_POLL_S` even when the workload ignores it (the
    caller then stops the group after :data:`INTERRUPT_GRACE_S`).

    Raises:
        KeyboardInterrupt: Ctrl-C arrived.
        SystemExit: SIGTERM or SIGHUP arrived (``128 + signum``).
        subprocess.TimeoutExpired: the workload outlived *timeout*.
    """
    deadline = time.monotonic() + timeout
    while True:
        target.check()
        remaining = max(0.0, deadline - time.monotonic())
        try:
            proc.wait(timeout=min(remaining, _SIGNAL_POLL_S))
        except subprocess.TimeoutExpired:
            if remaining <= _SIGNAL_POLL_S:  # that slice ran to the deadline
                raise subprocess.TimeoutExpired(proc.args, timeout) from None
            continue
        target.check()  # a workload that exited on the forwarded signal
        return


class LocalRunner:
    """Runs the captured workload as a local subprocess.

    Default and only runner shipped in v0.5.x. Future runners
    (Docker/K8s/SLURM) implement the same :class:`RunnerSpec` protocol;
    the orchestrator does not need to know which runner it has.
    """

    name: str = "local"
    #: The workload runs as this user, so an unfinished capsule may be owner-only.
    same_user: bool = True
    description: str = "Run the captured workload as a local subprocess (default)."

    def supports(self) -> tuple[bool, str]:
        # Local execution is always available — that's the contract.
        return True, ""

    @staticmethod
    def _supervise(
        proc: subprocess.Popen[bytes], pgid: int, target: _ForwardTarget, timeout: float
    ) -> RunnerJobResult:
        """Wait for the workload; stop its whole group on a timeout or an interruption.

        The deadline applies to the workload's *exit* (``proc.wait``); its pipes are
        drained in the background (:class:`_Drain`), so a detached child that keeps
        them open can neither stretch the run nor turn a success into a timeout
        (review capture-runners-10).
        """
        try:
            drains = (_Drain(proc.stdout, "stdout"), _Drain(proc.stderr, "stderr"))
        except Exception as exc:  # e.g. "can't start new thread"
            # The workload is already running: stop it, and do not say it never started.
            _signal_group(pgid, signal.SIGKILL)
            _reap(proc)
            reason = f"capture could not read the workload's output ({exc}); it was stopped"
            return RunnerJobResult(
                exit_code=proc.returncode or 1,  # lost output is never a success
                runner_status="killed",
                stderr=f"[novafabric] {reason}".encode(),
                runner_error=reason,
                runner_metadata=_incomplete("stdout", "stderr"),
            )
        try:
            target.attach(pgid)  # delivers a signal that arrived during the spawn
            try:
                _wait_for_exit(proc, target, timeout)
                timed_out = False
            except subprocess.TimeoutExpired:
                # Kill the entire process group (agent + all descendants).
                _signal_group(pgid, signal.SIGKILL)
                _reap(proc)
                timed_out = True
            # A signal while the output is collected (a detached child can hold
            # the pipes for _DRAIN_TIMEOUT_S) still interrupts the capture.
            stdout, stderr, metadata = _collect(drains, _DRAIN_TIMEOUT_S, target.check)
            target.check()
            if timed_out:
                return RunnerJobResult(
                    exit_code=124,
                    runner_status="timeout",
                    stdout=stdout,
                    stderr=stderr + b"\n[novafabric] capture timeout",
                    runner_error=f"workload exceeded {timeout}s wall-clock deadline",
                    runner_metadata=metadata,
                )
            return RunnerJobResult(
                exit_code=proc.returncode,
                runner_status="completed",
                stdout=stdout,
                stderr=stderr,
                runner_metadata=metadata,
            )
        except BaseException as exc:
            # Ctrl-C (SIGINT reaches only nova capture's own group) or a
            # forwarded SIGTERM/SIGHUP: stop the workload, then let the
            # interruption end the capture. Never leave it running alone.
            first = signal.SIGINT if isinstance(exc, KeyboardInterrupt) else signal.SIGTERM
            _stop_group(proc, pgid, first, target)  # a second Ctrl-C raises here
            if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                # The workload is stopped, so the orchestrator may finalise
                # the capsule before the interruption ends the capture.
                attach_interrupted_result(exc, _interrupted(drains, exc, target))
            raise

    def run(self, spec: RunnerJobSpec) -> RunnerJobResult:
        # The orchestrator passes a fully-prepared env (with
        # NOVAFABRIC_CAPSULE_DIR + NOVAFABRIC_SPAN_ID already set), but
        # the sitecustomize loader needs to live in a directory that
        # ends up on PYTHONPATH. We materialize it in a tmpdir for the
        # lifetime of the subprocess.
        with tempfile.TemporaryDirectory(prefix="nf_site_") as site_dir:
            write_capture_site(Path(site_dir))

            env = dict(spec.env)
            existing = env.get("PYTHONPATH", "")
            env["PYTHONPATH"] = f"{site_dir}:{existing}" if existing else site_dir

            timeout = spec.timeout_s if spec.timeout_s is not None else DEFAULT_TIMEOUT_S

            result: RunnerJobResult | None = None
            try:
                # start_new_session=True creates a new process group so that
                # on timeout we can kill the entire tree (agent + any SSH/tool
                # children it spawned), not just the immediate child.
                with _forward_termination() as target:
                    proc = subprocess.Popen(
                        spec.command,
                        env=env,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        start_new_session=True,
                        pass_fds=spec.inherit_fds,
                    )
                    pgid = proc.pid  # start_new_session: the child leads its own group
                    for fd in spec.inherit_fds:  # the run's lock
                        record_group(fd, pgid)
                    result = self._supervise(proc, pgid, target, timeout)
                return result
            except (KeyboardInterrupt, SystemExit) as exc:
                # A signal recorded after the last check is raised on leaving the block,
                # when the workload has already ended: hand over what was collected, or
                # the capsule is left unfinalised.
                if result is not None:
                    attach_interrupted_result(exc, interrupted_job_result(
                        exc, stdout=result.stdout, stderr=result.stderr,
                        runner_metadata=result.runner_metadata,
                    ))
                raise
            except FileNotFoundError as exc:
                # The commonest first-run mistake is a mistyped command name.
                # Say so in plain words when argv[0] really does not resolve on
                # the workload's PATH. If it DOES resolve, the ENOENT came from
                # somewhere else (e.g. a script whose shebang interpreter is
                # missing), so keep the OS's own wording rather than guess.
                argv0 = spec.command[0] if spec.command else ""
                if argv0 and shutil.which(argv0, path=env.get("PATH")) is None:
                    reason = f"command not found: {argv0}"
                else:
                    reason = str(exc)
                return RunnerJobResult(
                    exit_code=127,
                    runner_status="failed_setup",
                    # Escaped, as in ``_poll.read_log_pair``: argv[0] need not be UTF-8.
                    stderr=reason.encode(errors="backslashreplace"),
                    runner_error=reason,
                )
            except Exception as exc:
                return RunnerJobResult(
                    exit_code=127,
                    runner_status="failed_setup",
                    stderr=str(exc).encode(errors="backslashreplace"),
                    runner_error=str(exc),
                )
