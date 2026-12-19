"""The credential re-check of an open ``novafabric server`` stream cannot stall the server.

The re-check runs ``verify_token`` and the route's role check, which read SQLite (API keys,
role bindings). Two things were missing: it had no time limit, so a read that does not return
held the stream open for as long as it took, and the reads ran on the event loop, so every
other request waited for them. Now the whole check runs in a worker thread, with a time limit;
a check that does not answer in time is a failed check and ends the stream, as a refusal does.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any

import pytest

pytest.importorskip("fastapi")

from novafabric.serve.stream_guard import StreamGuard  # noqa: E402
from novafabric.server import stream_recheck  # noqa: E402
from novafabric.server.rbac import Role  # noqa: E402

RECHECK_S = 0.05


def _request() -> Any:
    guard = StreamGuard(recheck_s=RECHECK_S)
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(stream_guard=guard)))


async def _endless() -> AsyncIterator[str]:
    """A stream that would never end by itself."""
    while True:
        await asyncio.sleep(0.01)
        yield "data: tick\n\n"


async def _consume(request: Any) -> float:
    """Read the guarded stream until it ends; the seconds it stayed open."""
    started = time.monotonic()
    guarded = stream_recheck.guard_stream(request, _endless(), Role.reader)
    async for _ in guarded:
        if time.monotonic() - started > 8:
            pytest.fail("the stream was still open after 8 seconds")
    return time.monotonic() - started


def test_a_check_that_does_not_answer_in_time_ends_the_stream(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A blocking read, as a locked database is: the stream ends, with the reason logged."""

    async def hangs(_request: object) -> object:
        time.sleep(2.0)  # blocking, like a SQLite read that does not return
        return SimpleNamespace(roles=["admin"])

    monkeypatch.setattr(stream_recheck, "verify_token", hangs)
    monkeypatch.setattr(stream_recheck, "check_role", lambda *_a: None)
    monkeypatch.setattr(stream_recheck, "_RECHECK_TIMEOUT_S", 0.3)
    with caplog.at_level(logging.INFO, logger=stream_recheck.logger.name):
        open_for = asyncio.run(_consume(_request()))
    assert open_for < 1.5, f"a check that took 2 s held the stream for {open_for:.2f} s"
    assert any("timed out" in r.getMessage() for r in caplog.records)


def test_the_blocking_reads_do_not_stall_the_event_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    """While a check blocks for 0.6 s, the loop it was asked from keeps running."""

    async def blocks(_request: object) -> object:
        time.sleep(0.6)
        return SimpleNamespace(roles=["admin"])

    monkeypatch.setattr(stream_recheck, "verify_token", blocks)
    monkeypatch.setattr(stream_recheck, "check_role", lambda *_a: None)

    async def scenario() -> float:
        gaps: list[float] = []
        stop = asyncio.Event()

        async def heartbeat() -> None:
            last = time.monotonic()
            while not stop.is_set():
                await asyncio.sleep(0.01)
                now = time.monotonic()
                gaps.append(now - last)
                last = now

        beat = asyncio.ensure_future(heartbeat())
        allowed = await _still_allowed(_request())
        stop.set()
        await beat
        assert allowed is True
        return max(gaps)

    longest = asyncio.run(scenario())
    assert longest < 0.3, f"the event loop was blocked for {longest:.2f} s"


def test_the_whole_check_runs_off_the_loop_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    """Both the credential check and the role check, the two that read SQLite."""
    seen: dict[str, int] = {}

    async def verify(_request: object) -> object:
        seen["verify"] = threading.get_ident()
        return SimpleNamespace(roles=["admin"])

    def role(*_a: object) -> None:
        seen["role"] = threading.get_ident()

    monkeypatch.setattr(stream_recheck, "verify_token", verify)
    monkeypatch.setattr(stream_recheck, "check_role", role)

    async def scenario() -> int:
        assert await _still_allowed(_request()) is True
        return threading.get_ident()

    loop_thread = asyncio.run(scenario())
    assert set(seen) == {"verify", "role"}
    assert seen["verify"] != loop_thread
    assert seen["role"] != loop_thread


@pytest.mark.parametrize("error", [PermissionError("forbidden"), RuntimeError("store error")])
def test_a_refusal_or_an_error_is_still_a_failed_check(
    monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    async def refuses(_request: object) -> object:
        raise error

    monkeypatch.setattr(stream_recheck, "verify_token", refuses)

    async def scenario() -> bool:
        return await _still_allowed(_request())

    assert asyncio.run(scenario()) is False


def test_a_good_credential_keeps_the_stream_open(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fine(_request: object) -> object:
        return SimpleNamespace(roles=["admin"])

    monkeypatch.setattr(stream_recheck, "verify_token", fine)
    monkeypatch.setattr(stream_recheck, "check_role", lambda *_a: None)

    async def scenario() -> int:
        chunks = 0
        guarded = stream_recheck.guard_stream(_request(), _endless(), Role.reader)
        async for _ in guarded:
            chunks += 1
            if chunks >= 30:  # well past several re-checks of 0.05 s
                break
        await guarded.aclose()
        return chunks

    assert asyncio.run(scenario()) == 30


async def _still_allowed(request: Any) -> bool:
    """Run one re-check, as the guard does: ``guard_stream`` builds the closure."""
    captured: list[Any] = []

    class Capture:
        def guard(self, body: AsyncIterator[str], still_allowed: Any) -> AsyncIterator[str]:
            captured.append(still_allowed)
            return body

    request.app.state.stream_guard = Capture()
    stream_recheck.guard_stream(request, _endless(), Role.reader)
    return bool(await captured[0]())
