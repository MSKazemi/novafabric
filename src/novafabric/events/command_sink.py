"""Local command sink for lifecycle events (ADR-0137 D3, P2; experimental).

Pipes each event, as one JSON line, to the standard input of a command the
operator configured (``NOVA_EVENTS_COMMAND``), for example a script that
starts a CI job. Same contract as :class:`~novafabric.events.sinks.WebhookSink`:

- **Opt-in.** Built only when the operator names a command; there is no
  default command.
- **Fail-safe.** A command that cannot start, exits non-zero or runs past its
  timeout is logged and dropped. No exception leaves :meth:`CommandSink.send`.
- **Bounded.** Each attempt has a timeout (the child is killed when it runs
  past it), and retries are capped like the webhook's.
- **No shell.** The command runs from an argument list (``shell=False``);
  pipes and redirections need an explicit ``sh -c '...'``.
- **No recursion.** The child does not inherit ``NOVA_EVENTS_COMMAND``, so a
  hook that itself runs ``nova events emit`` (or ``nova validate``) cannot
  start itself again without end. It does not inherit the signing secret
  ``NOVA_EVENTS_SIGN_SECRET`` either.
- **Outbound.** The command may forward the event anywhere, so it receives
  the record without local-only payload keys (issue #276), like a webhook.

Logs name only the executable's file name: arguments may carry a token.
"""

from __future__ import annotations

import json
import logging
import math
import os
import subprocess
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from novafabric.events.sinks import (
    DEFAULT_BACKOFF_S,
    DEFAULT_MAX_RETRIES,
    DEFAULT_TIMEOUT_S,
    MAX_BACKOFF_S,
    MAX_RETRIES_CAP,
    DeliveryResult,
)

logger = logging.getLogger(__name__)

#: Variables removed from the child's environment: the command variable (a hook
#: that emits an event would otherwise run itself again, without end) and the
#: signing secret (the command receives the signed record, never the key).
CHILD_ENV_DROP = frozenset({"NOVA_EVENTS_COMMAND", "NOVA_EVENTS_SIGN_SECRET"})

#: Upper bound on one attempt. Emission runs on the workload's path, so a
#: configured timeout above this is lowered to it.
MAX_COMMAND_TIMEOUT_S = 60.0


def _bounded_timeout(timeout_s: float) -> float:
    """*timeout_s* within (0, MAX_COMMAND_TIMEOUT_S]; unusable values use the default."""
    if not math.isfinite(timeout_s) or timeout_s <= 0:
        return DEFAULT_TIMEOUT_S
    return min(timeout_s, MAX_COMMAND_TIMEOUT_S)


class CommandSink:
    """Runs one operator-configured command per event, the event on stdin."""

    outbound = True

    def __init__(
        self,
        argv: Sequence[str],
        *,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        max_retries: int = DEFAULT_MAX_RETRIES,
        backoff_s: float = DEFAULT_BACKOFF_S,
        env: Mapping[str, str] | None = None,
    ) -> None:
        if not argv or not argv[0]:
            raise ValueError("CommandSink needs a command to run")
        self._argv = tuple(argv)
        self._shown = Path(self._argv[0]).name
        self._timeout = _bounded_timeout(timeout_s)
        self._max_retries = min(max(0, max_retries), MAX_RETRIES_CAP)
        self._backoff = max(0.0, backoff_s)
        self._env = env

    @property
    def timeout_s(self) -> float:
        """The per-attempt timeout actually applied, after bounding."""
        return self._timeout

    @property
    def max_retries(self) -> int:
        """The retry count actually applied, after capping."""
        return self._max_retries

    def _child_env(self) -> dict[str, str]:
        source = os.environ if self._env is None else self._env
        return {k: v for k, v in source.items() if k not in CHILD_ENV_DROP}

    def send(self, record: dict[str, Any]) -> None:
        self.deliver(record)

    def deliver(self, record: dict[str, Any]) -> DeliveryResult:
        """Run the command with *record* on stdin; report the outcome, never raise."""
        try:
            payload = (json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8")
            env = self._child_env()
        except Exception as exc:  # noqa: BLE001 — fail-safe, never blocks
            return self._failed(1, f"cannot serialize the event: {type(exc).__name__}")

        error = "not run"
        for attempt in range(self._max_retries + 1):
            try:
                completed = subprocess.run(  # noqa: S603 — operator-configured argv, no shell
                    self._argv,
                    input=payload,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    env=env,
                    timeout=self._timeout,
                    check=False,
                )
            except subprocess.TimeoutExpired:
                error = f"timed out after {self._timeout:g}s"
            except OSError as exc:
                # The command cannot start (missing, not executable): another
                # attempt would fail the same way, so do not retry.
                reason = exc.strerror or type(exc).__name__
                return self._failed(attempt + 1, f"cannot start command: {reason}")
            except Exception as exc:  # noqa: BLE001 — fail-safe, never blocks
                error = f"{type(exc).__name__}"
            else:
                if completed.returncode == 0:
                    return DeliveryResult(ok=True, attempts=attempt + 1)
                error = f"exit status {completed.returncode}"
            if attempt < self._max_retries and self._backoff > 0:
                time.sleep(min(self._backoff * (2**attempt), MAX_BACKOFF_S))
        return self._failed(self._max_retries + 1, error)

    def _failed(self, attempts: int, error: str) -> DeliveryResult:
        logger.warning(
            "lifecycle command delivery failed command=%s after %d attempt(s): %s",
            self._shown,
            attempts,
            error,
        )
        return DeliveryResult(ok=False, attempts=attempts, error=error)
