"""Opt-in pre-execution hold on a ``record.tool`` body (experimental).

Nothing here runs unless the caller passed ``hold=``. The decider is the user's
own code; NovaFabric only asks it, bounds the wait, and reports what happened.

A decision (``True`` / ``False``) is always obeyed. A decider that times out,
raises or returns something else has decided nothing: the body then runs unless
the caller asked for fail-closed. The verdict is kept on the :class:`Gate` so the
capture hook can put it in the record without the hold depending on capture.

The decider runs in a daemon thread so that a stuck one cannot outlive the
timeout or keep the interpreter from exiting. Python cannot cancel it: after a
timeout it keeps running and its late answer is ignored. It gets a deep copy of the
arguments, so neither a changed argument nor a late change reaches the tool or makes
the call differ from its record.
"""

from __future__ import annotations

import asyncio
import contextvars
import copy
import inspect
import logging
import math
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

__all__ = [
    "DEFAULT_TIMEOUT_S",
    "HOLD_ERROR_TYPE_EXT",
    "HOLD_EXECUTED_EXT",
    "HOLD_EXT",
    "HOLD_FAIL_MODE_EXT",
    "HOLD_WAITED_MS_EXT",
    "Gate",
    "HoldPolicy",
    "HoldRequest",
    "ToolDeniedError",
    "Verdict",
]

_log = logging.getLogger(__name__)

DEFAULT_TIMEOUT_S = 60.0
#: ``approved`` | ``denied`` | ``timeout`` | ``error``
HOLD_EXT = "io.novafabric.hold"
#: Whether the body was let through (not whether it then succeeded).
HOLD_EXECUTED_EXT = "io.novafabric.hold_executed"
#: ``proceed`` | ``deny``: what a timeout or error does.
HOLD_FAIL_MODE_EXT = "io.novafabric.hold_fail_mode"
HOLD_WAITED_MS_EXT = "io.novafabric.hold_waited_ms"
#: Class name only: the message of a decider's exception may carry a secret.
HOLD_ERROR_TYPE_EXT = "io.novafabric.hold_error_type"

_POLL_S = 0.01


@dataclass(frozen=True)
class HoldRequest:
    """What the decider is asked about. The arguments are a deep copy of the call's."""

    tool_name: str
    tool_version: str
    mutation_class: str
    args: tuple[Any, ...]
    kwargs: dict[str, Any]


class ToolDeniedError(RuntimeError):
    """The hold did not let the tool body run."""

    def __init__(self, tool_name: str, outcome: str) -> None:
        why = "the decider denied it" if outcome == "denied" else (
            f"no decision ({outcome}) and the hold is fail-closed"
        )
        super().__init__(f"tool {tool_name!r} was not run: {why}")
        self.tool_name = tool_name
        self.outcome = outcome


@dataclass(frozen=True)
class HoldPolicy:
    decider: Callable[[HoldRequest], bool]
    timeout_s: float = DEFAULT_TIMEOUT_S
    fail_closed: bool = False

    def __post_init__(self) -> None:
        if not callable(self.decider) or any(
            inspect.iscoroutinefunction(f)
            for f in (self.decider, getattr(type(self.decider), "__call__", None))
        ):
            raise TypeError("record.tool: hold must be a plain (not async) callable")
        if not (math.isfinite(self.timeout_s) and self.timeout_s > 0):
            raise ValueError("record.tool: hold_timeout_s must be a positive finite number")


@dataclass(frozen=True)
class Verdict:
    outcome: str
    executed: bool
    fail_closed: bool
    waited_ms: int
    error_type: str | None = None

    def extensions(self) -> dict[str, Any]:
        ext: dict[str, Any] = {
            HOLD_EXT: self.outcome,
            HOLD_EXECUTED_EXT: self.executed,
            HOLD_FAIL_MODE_EXT: "deny" if self.fail_closed else "proceed",
            HOLD_WAITED_MS_EXT: self.waited_ms,
        }
        if self.error_type is not None:
            ext[HOLD_ERROR_TYPE_EXT] = self.error_type
        return ext


class _Ask:
    """One question to the decider, answered on its own thread."""

    def __init__(self, policy: HoldPolicy, make_request: Callable[[], HoldRequest]) -> None:
        self.done = threading.Event()
        self.answer: object = None
        self.error_type: str | None = None
        self.started = time.monotonic()
        try:
            request = make_request()
        except Exception as exc:  # noqa: BLE001 -- a copy runs the arguments' own code
            # Not asked about the live objects instead: that is what the copy prevents.
            self.error_type = type(exc).__name__
            self.done.set()
            return
        context = contextvars.copy_context()

        def run() -> None:
            try:
                self.answer = context.run(policy.decider, request)
                if inspect.iscoroutine(self.answer):
                    self.answer.close()  # never awaited, so it decided nothing
            except BaseException as exc:  # noqa: BLE001 -- reported as the outcome
                self.error_type = type(exc).__name__
            finally:
                self.done.set()

        try:
            threading.Thread(target=run, name="novafabric-hold", daemon=True).start()
        except RuntimeError as exc:
            self.error_type = type(exc).__name__
            self.done.set()


class Gate:
    """One call's hold. ``verdict`` is ``None`` until the body is about to run,
    which it never is when a mocked replay serves the recorded result."""

    def __init__(
        self, policy: HoldPolicy, fn: Callable[..., Any],
        tool_name: str, tool_version: str, mutation_class: str,
    ) -> None:
        self.verdict: Verdict | None = None
        self._policy = policy
        self._fn = fn
        self._labels = (tool_name, tool_version, mutation_class)

    def run(self, *args: Any, **kwargs: Any) -> Any:
        ask = self._ask(args, kwargs)
        ask.done.wait(self._policy.timeout_s)
        self._settle(ask)
        return self._fn(*args, **kwargs)

    async def run_async(self, *args: Any, **kwargs: Any) -> Any:
        ask = self._ask(args, kwargs)
        # Polled rather than handed to the default executor, whose shutdown would
        # wait for a stuck decider.
        deadline = ask.started + self._policy.timeout_s
        while not ask.done.is_set() and time.monotonic() < deadline:
            await asyncio.sleep(_POLL_S)
        self._settle(ask)
        return await self._fn(*args, **kwargs)

    def _ask(self, args: tuple[Any, ...], kwargs: dict[str, Any]) -> _Ask:
        def request() -> HoldRequest:
            # Copied together, so an object passed twice is still one object.
            copied_args, copied_kwargs = copy.deepcopy((args, kwargs))
            return HoldRequest(*self._labels, copied_args, copied_kwargs)

        return _Ask(self._policy, request)

    def _settle(self, ask: _Ask) -> None:
        """Record the verdict; raise :class:`ToolDeniedError` if the body may not run."""
        error_type = None
        if not ask.done.is_set():
            outcome = "timeout"
        elif ask.error_type is not None:
            outcome, error_type = "error", ask.error_type
        elif ask.answer is True:
            outcome = "approved"
        elif ask.answer is False:
            outcome = "denied"
        else:
            # A truthy "no" or a forgotten return must not read as a decision.
            outcome, error_type = "error", TypeError.__name__
        fail_closed = self._policy.fail_closed
        executed = outcome == "approved" or (outcome != "denied" and not fail_closed)
        self.verdict = Verdict(
            outcome, executed, fail_closed,
            max(0, int((time.monotonic() - ask.started) * 1000)), error_type,
        )
        name = self._labels[0]
        if outcome in ("timeout", "error"):
            _log.warning(
                "record.tool hold on %r: %s; %s", name, error_type or outcome,
                "running it (fail-open)" if executed else "not running it (fail-closed)",
            )
        if not executed:
            raise ToolDeniedError(name, outcome)
