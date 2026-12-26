"""Stop coverage's ``sysmon`` core keeping the ``eval``/``exec`` code objects of a run alive.

The core holds every code object it sees, so that ``id(code)`` stays unique. It never measures one
whose file name is ``<string>``, and holds those as well. pydantic and FastAPI evaluate each string
annotation when an app is built: one module here left 3 million of them, 2.3 GB, in its worker.

They are dropped after each test. Coverage's own callback stays in place: it finds the module of a
new file in its caller's frame, so a Python function around it makes every file look unmeasured.
"""

from __future__ import annotations

import sys
from typing import Any


def _running_tracer() -> Any:
    """Coverage's running ``sysmon`` tracer, or ``None``."""
    monitoring = sys.monitoring
    event = monitoring.events.PY_START
    for tool in range(6):
        if monitoring.get_tool(tool) == "coverage.py":
            # Reading a callback means taking it out and putting it back.
            callback = monitoring.register_callback(tool, event, None)
            monitoring.register_callback(tool, event, callback)
            return getattr(callback, "__self__", None)
    return None


class _StringCode:
    def __init__(self) -> None:
        self._tracer: Any = None
        self._checked = 0

    def drop(self) -> None:
        if not getattr(self._tracer, "sysmon_on", False):  # first call, or coverage restarted
            self._tracer, self._checked = _running_tracer(), 0
        held = getattr(self._tracer, "code_objects", None)
        if held is None:
            return
        end = len(held)  # another thread may append while this reads
        kept = []
        for code in held[self._checked : end]:
            if code.co_filename == "<string>":
                self._tracer.code_infos.pop(id(code), None)  # before its id can be used again
            else:
                kept.append(code)
        held[self._checked : end] = kept
        self._checked += len(kept)


_STRING_CODE = _StringCode()


def pytest_runtest_logfinish() -> None:
    """Imported into the root conftest."""
    _STRING_CODE.drop()
