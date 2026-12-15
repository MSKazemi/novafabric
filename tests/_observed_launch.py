"""What an observed launch looks like, for tests that build a replay report by hand.

A verdict can be ``faithful`` only when the launched process is a Python
interpreter and reported its observers installed; a synthetic event
log has to say so like a real one.
"""

from __future__ import annotations

from typing import Any

from novafabric.replay._launched_program import LaunchedProgram

OBSERVED_LAUNCH = LaunchedProgram(None)


def root_events(pid: int = 1) -> list[dict[str, Any]]:
    """The events an observed root process reports as it starts."""
    return [
        {"event": "observer_started", "role": "root", "pid": pid, "ppid": 0},
        {"event": "installed", "pid": pid},
        {"event": "network_observer_installed", "pid": pid},
        {"event": "process_observer_installed", "pid": pid},
    ]
