"""What holds while ``nova capture`` finalises: the workload is over, the streams are raw.

* A SIGTERM, SIGHUP or SIGQUIT that would kill the process there is deferred until the
  capsule is finished, then ends it with the workload's status. A second one kills at
  once, and ``nova doctor --recover`` redacts what was left.
* A failure there (a full disk, Ctrl-C) redacts the streams before it propagates; with
  maskers or ``--pii-subject``, which may not have run, it withholds the files. When
  even that is impossible the capsule stays owner-only, without ``capsule.yaml``, and
  the recovery command is printed.
"""

from __future__ import annotations

import functools
import signal
import sys
import threading
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from types import FrameType
from typing import Any, TypeVar, cast

from novafabric._capsule_incomplete import holds_unredacted_streams
from novafabric._command_line import nova_command
from novafabric.runners._types import process_exit_status

#: Set on an exception that ended finalisation: what ``nova capture`` should exit with.
EXIT_STATUS_ATTR = "novafabric_workload_exit_status"

_F = TypeVar("_F", bound=Callable[..., Any])

#: Set once the workload is over and never cleared. The daemon's cancel watcher reads
#: it in its worker, which is a new process for every run.
finalisation_started = threading.Event()


@dataclass
class _State:
    previous: dict[int, Any] = field(default_factory=dict)
    signum: int | None = None
    #: directory, run id, workload exit code, whether maskers apply
    capsule: tuple[Path, str, int, bool] | None = None


_CURRENT: ContextVar[_State | None] = ContextVar("nova_finalise_guard", default=None)


def defer_signals() -> None:
    """The workload has ended: from here a first termination signal waits."""
    finalisation_started.set()
    state = _CURRENT.get()
    if state is None or threading.current_thread() is not threading.main_thread():
        return

    def defer(signum: int, _frame: FrameType | None) -> None:
        if state.signum is None:
            state.signum = signum
            return
        signal.signal(signum, signal.SIG_DFL)
        signal.raise_signal(signum)

    for name in ("SIGTERM", "SIGHUP", "SIGQUIT"):
        sig = getattr(signal, name, None)
        # Only where the signal would kill: an ignored or custom handler is left alone.
        if sig is not None and signal.getsignal(sig) is signal.SIG_DFL:
            state.previous[sig] = signal.signal(sig, defer)


def capsule_to_protect(
    capsule_dir: Path, run_id: str, exit_code: int, *, masked: bool = False
) -> None:
    """*capsule_dir* has passed the tamper check and may be read and rewritten."""
    state = _CURRENT.get()
    if state is not None:
        state.capsule = (capsule_dir, run_id, exit_code, masked)


def _redact_what_is_left(state: _State, exc: BaseException) -> None:
    if state.capsule is None:
        return
    capsule_dir, run_id, exit_code, masked = state.capsule
    setattr(exc, EXIT_STATUS_ATTR, process_exit_status(exit_code))
    if not holds_unredacted_streams(capsule_dir):
        return  # the main scan had finished
    from novafabric.capture.recover import redact_after_failed_finalise

    outcome = redact_after_failed_finalise(run_id, capsule_dir, masked=masked)
    where = ("--capsules", capsule_dir.parent)
    again = f"`{nova_command('nova doctor', options=['--recover', where])}`"
    if outcome.status == "recovered" and not masked:
        message = f"capture did not finish; the streams in {capsule_dir} were redacted."
    elif outcome.status == "recovered":
        message = (
            f"capture did not finish; maskers or --pii-subject are configured, so the "
            f"files in {capsule_dir} were withheld."
        )
    elif outcome.withheld and outcome.kept:
        message = (
            f"capture did not finish; the files in {capsule_dir} were withheld, except "
            f"{', '.join(outcome.kept)}, which could be neither rewritten nor removed. "
            f"Run {again}."
        )
    elif outcome.withheld:
        message = (
            f"capture did not finish; the files in {capsule_dir} were withheld, but the "
            f"capsule could not be completed ({outcome.detail}). Run {again}."
        )
    elif masked:
        message = (
            f"the files in {capsule_dir} are NOT withheld ({outcome.detail}). Run "
            f"{again} to withhold them."
        )
    else:
        message = (
            f"the streams in {capsule_dir} are NOT redacted ({outcome.detail}). Run "
            f"{again} to redact them."
        )
    print(f"[novafabric] ✗ {message}", file=sys.stderr)


def guard_finalisation(run: _F) -> _F:
    """Decorate ``CaptureOrchestrator.run``."""

    @functools.wraps(run)
    def guarded(*args: Any, **kwargs: Any) -> Any:
        state = _State()
        token = _CURRENT.set(state)
        try:
            result = run(*args, **kwargs)
        except BaseException as exc:
            _redact_what_is_left(state, exc)
            raise
        finally:
            for sig, handler in state.previous.items():
                signal.signal(sig, handler)
            _CURRENT.reset(token)
        if state.signum is not None:
            status = process_exit_status(result.exit_code)
            print(
                f"[novafabric] signal {state.signum} arrived while the capsule was being "
                f"written; it was finished first: {result.capsule_dir}",
                file=sys.stderr,
            )
            raise SystemExit(status)
        return result

    return cast(_F, guarded)
