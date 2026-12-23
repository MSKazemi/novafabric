"""A stand-in for a preflighted bubblewrap, for server replay tests.

The server runs a mocked replay only under bubblewrap, which cannot start on the test
machines (unprivileged user namespaces are denied there). This stand-in runs the command
**unconfined** and records what it was asked to make writable: a test using it checks the
server's wiring, never the isolation.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from novafabric.replay import _hermetic


@dataclass(frozen=True)
class StandInBwrap(_hermetic.HermeticSandbox):
    #: ``(writable, cwd)`` of every command it was asked to wrap.
    calls: list[tuple[list[Path], Path]] = field(default_factory=list)
    #: The read list of each of those commands (``None``: the whole host).
    reads: list[tuple[Path, ...] | None] = field(default_factory=list)
    #: The directories each of those commands was given read-only.
    read_onlys: list[tuple[Path, ...]] = field(default_factory=list)

    def wrap(self, command: Sequence[str], *, writable: Sequence[Path], cwd: Path) -> list[str]:
        self.calls.append(([Path(p) for p in writable], Path(cwd)))
        self.reads.append(getattr(self, "readable", None))
        self.read_onlys.append(tuple(getattr(self, "read_only", ())))
        return list(command)

    def trace_connects(
        self, command: list[str], *, writable: Sequence[Path], **_probe: object
    ) -> _hermetic.ConnectTrace:
        # Unconfined, so there are no refused connects to count. The real probe would also
        # record its own ``wrap`` here, as if it were a command the server ran.
        return _hermetic.ConnectTrace(command)

    def environment(self, env: Mapping[str, str], tmp_dir: Path) -> dict[str, str]:
        return dict(env)


def install(monkeypatch: pytest.MonkeyPatch) -> StandInBwrap:
    """Make the bubblewrap preflight hand out a stand-in for this test."""
    stand_in = StandInBwrap(bwrap="stand-in", version=None)
    monkeypatch.setattr(_hermetic, "preflight", lambda **_kwargs: stand_in)
    return stand_in
