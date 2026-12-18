"""Hold ``logging``'s lock while pytest walks the logger registry.

pytest (9.2.0 and earlier) walks ``logging.Logger.manager.loggerDict`` without that lock at
the start of every setup, call and teardown. A thread that creates a logger in that moment,
for example a background delivery making its first HTTP request, raises
``RuntimeError: dictionary changed size during iteration`` in whichever test is starting.
The upstream fix, pytest-dev/pytest#15238 (merged 2026-11-28), is not in a release yet.
Remove this module once a pytest release containing it is pinned. Loaded by
``tests/conftest.py``.
"""

from __future__ import annotations

import logging
from typing import Any

from _pytest.logging import catching_logs

_unlocked_enter = catching_logs.__enter__


def _enter_with_the_logging_lock(self: catching_logs[Any]) -> Any:
    # Re-entrant, and the lock ``logging.getLogger`` takes before it adds a logger.
    with logging._lock:  # type: ignore[attr-defined]
        return _unlocked_enter(self)


catching_logs.__enter__ = _enter_with_the_logging_lock  # type: ignore[method-assign]
