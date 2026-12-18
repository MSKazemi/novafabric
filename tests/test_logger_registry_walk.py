"""Another thread may create a logger while pytest walks the logger registry.

pytest walks ``logging``'s registry at the start of every setup, call and teardown, to attach
its capture handlers. Without the logging lock, a logger created by another thread in that
moment raises ``RuntimeError: dictionary changed size during iteration``, and the report
shows only ``contextlib``. ``tests/_logger_registry.py`` holds the lock for the walk.
"""

from __future__ import annotations

import logging
import threading

from _pytest.logging import catching_logs

_PROBE = "nova-test.registry-walk"
_LATE = "nova-test.registry-walk-late"


class _LetsAnotherThreadIn(logging.Logger):
    """pytest reads ``propagate`` of each logger mid-walk: another thread gets its turn there."""

    other: threading.Thread | None = None

    @property
    def propagate(self) -> bool:
        if self.other is None:
            self.other = threading.Thread(target=logging.getLogger, args=(_LATE,), daemon=True)
            self.other.start()
            # Returns early when the thread can insert, and times out when it must wait.
            self.other.join(timeout=0.5)
        return True

    @propagate.setter
    def propagate(self, value: bool) -> None:
        pass  # set by Logger.__init__


def test_a_logger_created_during_the_walk_does_not_break_it() -> None:
    registry = logging.Logger.manager.loggerDict
    probe = _LetsAnotherThreadIn(_PROBE)
    registry[_PROBE] = probe
    try:
        with catching_logs(logging.NullHandler()):
            pass
        assert probe.other is not None, "pytest no longer reads propagate while it walks"
        probe.other.join(timeout=10)
        assert _LATE in registry, "the other thread still creates its logger, after the walk"
    finally:
        registry.pop(_PROBE, None)
        registry.pop(_LATE, None)
