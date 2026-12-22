"""The cap on reports ``nova serve`` has built, or is building, and not yet sent."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from novafabric.serve.app import create_app
from novafabric.serve.unsent import (
    CHUNK_BYTES,
    DEFAULT_MAX_UNSENT_REPORTS,
    ENV_MAX_UNSENT_REPORTS,
    UnsentReportsMiddleware,
    max_unsent_reports,
)

TOKEN = "test-token-1234567890abcdef"
PROXIED = {"x-forwarded-for": "10.0.0.7"}


@pytest.fixture(autouse=True)
def _clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(ENV_MAX_UNSENT_REPORTS, raising=False)
    monkeypatch.delenv("NOVA_OIDC_ISSUER", raising=False)
    monkeypatch.delenv("NOVA_OIDC_CLIENT_ID", raising=False)


def _app(tmp_path: Path, **kwargs: Any) -> Any:
    for name in ("run-a", "run-b"):
        capsule = tmp_path / "runs" / name
        capsule.mkdir(parents=True, exist_ok=True)
        (capsule / "capsule.yaml").write_text(f"run_id: {name}\n")
        for stream in ("env.lock", "tool-calls.jsonl", "model-calls.jsonl"):
            (capsule / stream).write_text("")
    return create_app(
        token=TOKEN, capsule_dir=tmp_path / "runs", db_path=tmp_path / "registry.db",
        static_dir=None, **kwargs,
    )


class Client:
    """One ``GET`` spoken to the app in ASGI; with *stall*, it never takes the body."""

    def __init__(
        self,
        app: Any,
        path: str,
        *,
        query: str = "",
        headers: dict[str, str] | None = None,
        token: str | None = TOKEN,
        stall: bool = False,
    ) -> None:
        sent = {"host": "127.0.0.1:4321", **(headers or {})}
        if token:
            sent["authorization"] = f"Bearer {token}"
        self._scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": path,
            "raw_path": path.encode(),
            "query_string": query.encode(),
            "root_path": "",
            "headers": [(k.encode(), v.encode()) for k, v in sent.items()],
            "client": ("127.0.0.1", 50000),
            "server": ("127.0.0.1", 4321),
        }
        self._app = app
        self._stall = stall
        self._asked = False
        self.status = 0
        self.headers: dict[str, str] = {}
        self.sending = asyncio.Event()
        self.resume = asyncio.Event()

    async def _receive(self) -> dict[str, Any]:
        if not self._asked:
            self._asked = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    async def _send(self, message: dict[str, Any]) -> None:
        if message["type"] == "http.response.start":
            self.status = message["status"]
            self.headers = {k.decode(): v.decode() for k, v in message["headers"]}
        elif self._stall:
            self.sending.set()
            await self.resume.wait()

    async def run(self) -> Client:
        await self._app(self._scope, self._receive, self._send)
        return self


def _diff(app: Any, **kwargs: Any) -> Client:
    return Client(app, "/api/diff", query="run_a=run-a&run_b=run-b", **kwargs)


async def _while_one_is_unsent(app: Any, then: Client) -> tuple[Client, Client]:
    """*then*, asked while a comparison is built and not taken; then the stalled one."""
    stalled = _diff(app, stall=True)
    task = asyncio.ensure_future(stalled.run())
    await asyncio.wait_for(stalled.sending.wait(), 20)
    try:
        await asyncio.wait_for(then.run(), 20)
    finally:
        stalled.resume.set()
        await asyncio.wait_for(task, 20)
    return then, stalled


def test_a_further_report_is_refused_until_one_has_been_sent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(ENV_MAX_UNSENT_REPORTS, "1")
    app = _app(tmp_path)

    async def scenario() -> tuple[int, str, int, int]:
        refused, stalled = await _while_one_is_unsent(app, _diff(app))
        after = await _diff(app).run()
        return refused.status, refused.headers["retry-after"], stalled.status, after.status

    assert asyncio.run(scenario()) == (503, "5", 200, 200)


@pytest.mark.parametrize(
    "path", ["/api/reports/throughput", "/api/reports/policy-audit/export"]
)
def test_the_other_reports_share_the_cap(
    path: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(ENV_MAX_UNSENT_REPORTS, "1")
    app = _app(tmp_path)

    async def scenario() -> int:
        refused, _ = await _while_one_is_unsent(app, Client(app, path))
        return refused.status

    assert asyncio.run(scenario()) == 503


def test_other_routes_and_missing_credentials_are_not_counted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(ENV_MAX_UNSENT_REPORTS, "1")
    app = _app(tmp_path)

    async def scenario() -> tuple[int, int]:
        other, _ = await _while_one_is_unsent(app, Client(app, "/api/version"))
        anonymous, _ = await _while_one_is_unsent(app, _diff(app, token=None))
        return other.status, anonymous.status

    assert asyncio.run(scenario()) == (200, 401)


def test_a_send_that_fails_gives_the_place_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(ENV_MAX_UNSENT_REPORTS, "1")
    app = _app(tmp_path)

    async def scenario() -> int:
        stalled = _diff(app, stall=True)
        task = asyncio.ensure_future(stalled.run())
        await asyncio.wait_for(stalled.sending.wait(), 20)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        return (await _diff(app).run()).status

    assert asyncio.run(scenario()) == 200


@pytest.mark.parametrize(
    ("shared", "headers", "expected"),
    [(False, {}, None), (True, {}, DEFAULT_MAX_UNSENT_REPORTS),
     (False, PROXIED, DEFAULT_MAX_UNSENT_REPORTS)],
)
def test_the_default_applies_where_the_server_is_shared(
    shared: bool, headers: dict[str, str], expected: int | None
) -> None:
    assert max_unsent_reports(shared=shared, headers=headers) == expected


@pytest.mark.parametrize(("raw", "expected"), [("3", 3), ("0", None), ("many", 8)])
def test_the_setting(raw: str, expected: int | None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ENV_MAX_UNSENT_REPORTS, raw)
    assert max_unsent_reports(shared=True, headers={}) == expected


@pytest.mark.parametrize("held", [True, False])
def test_a_counted_body_is_handed_on_in_pieces(held: bool) -> None:
    """So that the place is given back only when the transport took nearly all of it."""
    body = bytes(range(256)) * 1024

    async def inner(scope: Any, receive: Any, send: Any) -> None:
        if held:
            scope["nova.unsent"].append(lambda: released.append(len(messages)))
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": body})

    messages: list[dict[str, Any]] = []
    released: list[int] = []

    async def send(message: dict[str, Any]) -> None:
        messages.append(message)

    async def receive() -> dict[str, Any]:
        raise AssertionError("not read")

    asyncio.run(UnsentReportsMiddleware(inner)({"type": "http"}, receive, send))

    pieces = messages[1:]
    assert b"".join(m["body"] for m in pieces) == body
    if held:
        assert max(len(m["body"]) for m in pieces) <= CHUNK_BYTES
        assert [m["more_body"] for m in pieces] == [True] * (len(pieces) - 1) + [False]
        assert released == [len(messages)]
    else:
        assert len(pieces) == 1 and released == []
