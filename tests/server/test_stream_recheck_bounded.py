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
from pathlib import Path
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


def test_stalled_rechecks_are_bounded_and_leave_the_sync_endpoints_alone(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """More stalled re-checks than the limit: no more threads than it, the rest end at once."""
    import anyio.to_thread

    limit = 2
    monkeypatch.setattr(stream_recheck, "_RECHECK_THREADS", limit)
    monkeypatch.setattr(stream_recheck, "_slots", threading.BoundedSemaphore(limit))
    monkeypatch.setattr(stream_recheck, "_RECHECK_TIMEOUT_S", 0.3)
    lock = threading.Lock()
    running = {"now": 0, "peak": 0}

    async def stalls(_request: object) -> object:
        with lock:
            running["now"] += 1
            running["peak"] = max(running["peak"], running["now"])
        time.sleep(1.0)  # blocking, and not interruptible
        with lock:
            running["now"] -= 1
        return SimpleNamespace(roles=["admin"])

    monkeypatch.setattr(stream_recheck, "verify_token", stalls)
    monkeypatch.setattr(stream_recheck, "check_role", lambda *_a: None)

    async def scenario() -> tuple[list[bool], str, bool]:
        # What a sync endpoint does while the re-checks are stalled: it runs in the thread pool.
        checks = [asyncio.ensure_future(_still_allowed(_request())) for _ in range(5)]
        await asyncio.sleep(0.1)
        answered = await asyncio.wait_for(anyio.to_thread.run_sync(lambda: "ok"), timeout=0.5)
        results = list(await asyncio.gather(*checks))
        await asyncio.sleep(1.3)  # the abandoned threads finish and give their slots back

        async def fine(_request: object) -> object:
            return SimpleNamespace(roles=["admin"])

        monkeypatch.setattr(stream_recheck, "verify_token", fine)
        again = await _still_allowed(_request())
        return results, answered, again

    with caplog.at_level(logging.WARNING, logger=stream_recheck.logger.name):
        results, answered, again = asyncio.run(scenario())
    assert results == [False] * 5
    assert running["peak"] == limit, running
    assert answered == "ok"
    assert again is True  # the slots were given back by the threads, not lost
    messages = [r.getMessage() for r in caplog.records]
    assert sum("threads are busy" in m for m in messages) == 5 - limit
    assert sum("timed out after" in m for m in messages) == limit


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


def test_more_streams_than_threads_stay_open_when_all_recheck_at_once(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A write wakes every stream together. With a healthy store they queue; none is ended."""
    limit = 2
    monkeypatch.setattr(stream_recheck, "_RECHECK_THREADS", limit)
    monkeypatch.setattr(stream_recheck, "_slots", threading.BoundedSemaphore(limit))

    async def quick(_request: object) -> object:
        time.sleep(0.05)
        return SimpleNamespace(roles=["admin"])

    monkeypatch.setattr(stream_recheck, "verify_token", quick)
    monkeypatch.setattr(stream_recheck, "check_role", lambda *_a: None)

    async def scenario() -> list[bool]:
        return list(await asyncio.gather(*(_still_allowed(_request()) for _ in range(10))))

    with caplog.at_level(logging.WARNING, logger=stream_recheck.logger.name):
        results = asyncio.run(scenario())
    assert results == [True] * 10
    assert not caplog.records, caplog.text


@pytest.mark.parametrize("next_check", ["answers", "hangs"])
def test_a_revocation_ends_the_stream_within_the_documented_bound(
    monkeypatch: pytest.MonkeyPatch, next_check: str
) -> None:
    """The bound is one interval plus twice the time limit.

    The worst case: access is taken away just after a slow check has read it, so that check
    still passes, and the one an interval later is the first to see the change.
    """
    limit_s = 0.5
    monkeypatch.setattr(stream_recheck, "_RECHECK_TIMEOUT_S", limit_s)
    revoked = threading.Event()
    revoked_at: list[float] = []

    async def reads_then_dawdles(_request: object) -> object:
        if revoked.is_set():
            time.sleep(0.4 if next_check == "answers" else 1.5)
            if next_check == "answers":
                raise PermissionError("revoked")
        else:
            revoked.set()  # taken away right after this check's read
            revoked_at.append(time.monotonic())
            time.sleep(0.4)
        return SimpleNamespace(roles=["admin"])

    monkeypatch.setattr(stream_recheck, "verify_token", reads_then_dawdles)
    monkeypatch.setattr(stream_recheck, "check_role", lambda *_a: None)

    async def scenario() -> float:
        await _consume(_request())
        return time.monotonic()

    ended_at = asyncio.run(scenario())
    bound = RECHECK_S + 2 * limit_s
    assert ended_at - revoked_at[0] < bound + 0.3  # 0.3 s: scheduling on a loaded runner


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


# ---------- the real stores, read from the worker thread ----------
#
# Every store call opens its own connection and closes it in the same call
# (``registry/store.py:get_connection`` is called by ``api_keys._get_conn``,
# ``rbac_store._get_conn``, ``workspace_store._get_conn`` and ``scim_store.is_deprovisioned``),
# so nothing is shared between threads. These runs read the real stores from the worker thread
# with nothing stubbed: a ``sqlite3.ProgrammingError`` ("objects created in a thread can only
# be used in that same thread") would end the stream, so the stream staying open fails them.


def _real_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    from novafabric.server.app import create_app
    from novafabric.server.config import ServerConfig
    from novafabric.server.offline_tokens import generate_keypair

    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_JOBS_DB", str(tmp_path / "jobs.db"))
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(tmp_path / "capsules"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.setenv("NOVA_SERVE_STREAM_RECHECK_SECONDS", str(RECHECK_S))
    pem = tmp_path / "keys" / "offline-key.pem"
    generate_keypair(pem)
    config = ServerConfig(
        local_token="local-admin-token-for-tests-0123456789",
        db_path=str(tmp_path / "registry.db"),
        offline_key_path=str(pem),
    )
    return create_app(config)


def _real_request(app: Any, token: str) -> Any:
    from starlette.requests import Request

    return Request(
        {
            "type": "http", "method": "GET", "path": "/v0/replays/r/events", "query_string": b"",
            "headers": [(b"authorization", f"Bearer {token}".encode())],
            "app": app, "path_params": {}, "state": {},
        }
    )


async def _chunks_before_the_end(request: Any, limit: int) -> int:
    count = 0
    guarded = stream_recheck.guard_stream(request, _endless(), Role.reader)
    async for _ in guarded:
        count += 1
        if count >= limit:
            break
    await guarded.aclose()
    return count


def _credential(kind: str, tmp_path: Path) -> tuple[str, Any]:
    """A credential good only through a real store, and what takes that authority away."""
    from novafabric.server import api_keys, rbac_store, workspace_store
    from novafabric.server.offline_tokens import issue_token

    db = tmp_path / "registry.db"
    if kind == "api-key":
        key, record = api_keys.create_key("viewer@example.com", ["reader"], actor="t", db_path=db)
        return key, lambda: api_keys.revoke_key(record["key_id"], actor="t", db_path=db)
    # A token with no roles of its own: the role bindings in the registry are its authority.
    token = issue_token("carol@example.com", [], 1, tmp_path / "keys" / "offline-key.pem")
    org = workspace_store.create_org("o", "o", "t", db_path=db)
    ws = workspace_store.create_workspace(org["id"], "w", "w", "t", db_path=db)
    if kind == "global-role":
        workspace_store.add_membership("other@example.com", "workspace", ws["id"], "reader", "t", db_path=db)
        rbac_store.assign_role("carol@example.com", "reader", "t", db_path=db)
        return token, lambda: rbac_store.revoke_role("carol@example.com", "reader", db_path=db)
    workspace_store.add_membership("carol@example.com", "workspace", ws["id"], "reader", "t", db_path=db)
    return token, lambda: workspace_store.remove_membership(
        "carol@example.com", "workspace", ws["id"], "reader", db_path=db
    )


@pytest.mark.parametrize("kind", ["api-key", "global-role", "membership"])
def test_a_good_credential_with_the_real_stores_keeps_the_stream_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, kind: str
) -> None:
    app = _real_app(tmp_path, monkeypatch)
    token, _remove = _credential(kind, tmp_path)
    with caplog.at_level(logging.INFO, logger=stream_recheck.logger.name):
        # 60 chunks span a second: well over a dozen re-checks of 0.05 s, each a real read.
        count = asyncio.run(_chunks_before_the_end(_real_request(app, token), 60))
    assert count == 60
    assert not [r for r in caplog.records if "re-check" in r.getMessage()], caplog.text


@pytest.mark.parametrize("kind", ["api-key", "global-role", "membership"])
def test_taking_the_authority_away_in_the_real_store_ends_the_stream(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """The control: the check really reads the store from the worker thread."""
    app = _real_app(tmp_path, monkeypatch)
    token, remove = _credential(kind, tmp_path)

    async def scenario() -> int:
        request = _real_request(app, token)
        count = 0
        guarded = stream_recheck.guard_stream(request, _endless(), Role.reader)
        async for _ in guarded:
            count += 1
            if count == 10:
                remove()
            if count > 400:
                pytest.fail("the stream was not ended after the authority was removed")
        return count

    assert asyncio.run(scenario()) < 400
