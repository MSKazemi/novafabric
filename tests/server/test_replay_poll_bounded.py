"""The job polling of the replay event stream cannot stall ``novafabric server``.

The stream reads the jobs database every 100 ms. Those reads ran on the event loop, so one
that waited on a locked database held every other request with it.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import threading
import time
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest

pytest.importorskip("fastapi")

from novafabric.jobs import JobNotFoundError, JobState  # noqa: E402
from novafabric.serve.stream_guard import StreamGuard  # noqa: E402
from novafabric.server.auth import AuthContext  # noqa: E402
from novafabric.server.routes import replays  # noqa: E402

_DONE = SimpleNamespace(state=JobState.SUCCEEDED)
_RUNNING = SimpleNamespace(state=JobState.RUNNING)


async def _read_stream() -> str:
    """Open the event stream and read it to its end."""
    state = SimpleNamespace(stream_guard=StreamGuard(recheck_s=60.0))
    request: Any = SimpleNamespace(app=SimpleNamespace(state=state), path_params={})
    admin = AuthContext(subject="poll@example.com", roles=["admin"])
    response = await replays.replay_events(request, "r-poll", last_event_id=None, _auth=admin)
    return "".join([str(chunk) async for chunk in response.body_iterator])


def _reads(monkeypatch: pytest.MonkeyPatch, read: Callable[[str], object]) -> None:
    monkeypatch.setattr(replays, "_get_job", lambda _id: _RUNNING)
    monkeypatch.setattr(replays, "_current_job", read)


def test_a_slow_job_read_does_not_block_the_event_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def slow(_id: str) -> object:
        time.sleep(0.5)  # blocking, as a locked database is
        return _DONE

    _reads(monkeypatch, slow)

    async def scenario() -> tuple[float, str]:
        longest = 0.0
        stream = asyncio.ensure_future(_read_stream())
        last = time.monotonic()
        while not stream.done():
            await asyncio.sleep(0.01)
            now = time.monotonic()
            longest, last = max(longest, now - last), now
        return longest, await stream

    longest, body = asyncio.run(scenario())
    assert longest < 0.3, f"the event loop was blocked for {longest:.2f} s"
    assert '"completed"' in body


def test_reads_that_never_return_are_bounded_and_end_the_streams(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    limit = 2
    monkeypatch.setattr(replays, "_poll_slots", threading.BoundedSemaphore(limit))
    monkeypatch.setattr(replays, "_POLL_TIMEOUT_S", 0.3)
    release = threading.Event()
    lock = threading.Lock()
    started: list[str] = []

    def stuck(replay_id: str) -> object:
        with lock:
            started.append(replay_id)
        release.wait(5.0)
        return _DONE

    _reads(monkeypatch, stuck)

    async def scenario() -> list[str]:
        return list(await asyncio.gather(*[_read_stream() for _ in range(5)]))

    try:
        with caplog.at_level(logging.WARNING, logger=replays.logger.name):
            bodies = asyncio.run(scenario())
    finally:
        release.set()
    assert bodies == [""] * 5
    assert len(started) == limit
    assert sum("jobs database" in r.getMessage() for r in caplog.records) == 5


@pytest.mark.parametrize(
    ("error", "warns"),
    [(JobNotFoundError("gone"), False), (sqlite3.OperationalError("locked"), True)],
)
def test_a_failed_read_still_ends_the_stream(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    error: Exception,
    warns: bool,
) -> None:
    def fails(_id: str) -> object:
        raise error

    _reads(monkeypatch, fails)
    with caplog.at_level(logging.WARNING, logger=replays.logger.name):
        assert asyncio.run(_read_stream()) == ""
    assert any("jobs database unreadable" in r.getMessage() for r in caplog.records) is warns


def test_a_locked_database_is_reported_by_sqlite_before_the_time_limit() -> None:
    """The limit is for a read that never returns, not for one SQLite is still retrying."""
    assert replays._POLL_TIMEOUT_S > 30.0  # JobStore's busy timeout
