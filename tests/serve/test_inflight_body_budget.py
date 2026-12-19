"""How many request-body bytes ``nova serve`` holds at once.

``NOVA_SERVE_MAX_BODY_BYTES`` bounds one body; ``NOVA_SERVE_MAX_INFLIGHT_BODY_BYTES``
bounds all the bodies in hand together. Requests are driven straight into the app,
so that one of them can be held half-sent while another arrives.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from novafabric.serve import inflight_bodies  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "test-token-1234567890abcdef"
KIB = 1024
MIB = 1024 * KIB
CAP = 8 * KIB
BUDGET = 10 * KIB
ENV = "NOVA_SERVE_MAX_INFLIGHT_BODY_BYTES"
QUERY = "/api/query"
AUTH = {"authorization": f"Bearer {TOKEN}", "content-type": "application/json"}


def _app(tmp_path: Path, *, budget: int | None = BUDGET, **kwargs: Any) -> Any:
    (tmp_path / "runs").mkdir(exist_ok=True)
    return create_app(
        token=TOKEN,
        capsule_dir=tmp_path / "runs",
        db_path=tmp_path / "r.db",
        static_dir=None,
        max_inflight_body_bytes=budget,
        **kwargs,
    )


@pytest.fixture(autouse=True)
def _small_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVA_SERVE_MAX_BODY_BYTES", str(CAP))
    monkeypatch.delenv(ENV, raising=False)


class _Call:
    """One request whose body the test hands over piece by piece."""

    def __init__(
        self,
        app: Any,
        path: str = QUERY,
        headers: dict[str, str] | None = None,
        *,
        declared: int | None = None,
    ) -> None:
        raw = {"host": "127.0.0.1:4321", **(AUTH if headers is None else headers)}
        if declared is None:
            raw["transfer-encoding"] = "chunked"
        else:
            raw["content-length"] = str(declared)
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": path,
            "raw_path": path.encode(),
            "query_string": b"",
            "root_path": "",
            "headers": [(k.encode(), v.encode()) for k, v in raw.items()],
            "client": ("127.0.0.1", 50000),
            "server": ("127.0.0.1", 4321),
        }
        self.status = 0
        self.headers: dict[str, str] = {}
        self.reads = 0
        self._out = bytearray()
        self._in: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._idle = asyncio.Event()
        self.task = asyncio.ensure_future(app(scope, self._receive, self._send))

    async def _receive(self) -> dict[str, Any]:
        if self._in.empty():
            self._idle.set()
        message = await self._in.get()
        self.reads += 1
        return message

    async def _send(self, message: dict[str, Any]) -> None:
        if message["type"] == "http.response.start":
            self.status = message["status"]
            self.headers = {k.decode(): v.decode() for k, v in message["headers"]}
        elif message["type"] == "http.response.body":
            self._out.extend(message.get("body", b""))

    async def feed(self, chunk: bytes) -> None:
        """Hand over *chunk*, with more to come, and wait until it was taken."""
        self._idle.clear()
        self._in.put_nowait({"type": "http.request", "body": chunk, "more_body": True})
        waiter = asyncio.ensure_future(self._idle.wait())
        done, _ = await asyncio.wait(
            {waiter, self.task}, timeout=20, return_when=asyncio.FIRST_COMPLETED
        )
        waiter.cancel()
        assert done, "the app neither took the piece nor answered"

    async def finish(self, chunk: bytes = b"") -> "_Call":
        self._in.put_nowait({"type": "http.request", "body": chunk, "more_body": False})
        return await self.answered()

    def hang_up(self) -> None:
        self._in.put_nowait({"type": "http.disconnect"})

    async def answered(self) -> "_Call":
        await asyncio.wait_for(asyncio.shield(self.task), 20)
        return self

    @property
    def body(self) -> Any:
        return json.loads(bytes(self._out))


def _query(size: int) -> bytes:
    body = json.dumps({"q": json.dumps({"select": ["count()"]})}).encode()
    return body + b" " * (size - len(body))


async def _holding(app: Any, size: int, path: str = QUERY) -> _Call:
    """A request the server has read *size* bytes of and is waiting for more."""
    call = _Call(app, path)
    await call.feed(_query(size))
    assert call.status == 0
    return call


async def _release(call: _Call) -> None:
    call.hang_up()
    await call.answered()


# ---------- the refusal ----------


def test_a_body_beyond_the_budget_is_answered_503_with_retry_after(tmp_path: Path) -> None:
    async def scenario() -> None:
        app = _app(tmp_path)
        first = await _holding(app, 6 * KIB)

        second = await _Call(app, declared=6 * KIB).answered()

        assert second.status == 503
        assert second.headers["retry-after"] == "5"
        assert second.reads == 0, "a declared length that does not fit is not read"
        detail = second.body["detail"]
        assert ENV in detail and f"{BUDGET:,}" in detail
        await _release(first)

    asyncio.run(scenario())


def test_a_body_of_unknown_length_is_refused_as_it_is_read(tmp_path: Path) -> None:
    async def scenario() -> None:
        app = _app(tmp_path)
        first = await _holding(app, 6 * KIB)
        second = _Call(app)
        await second.feed(b" " * (3 * KIB))
        assert second.status == 0

        await second.finish(b" " * (3 * KIB))

        assert second.status == 503
        assert second.headers["retry-after"] == "5"
        await _release(first)

    asyncio.run(scenario())


def test_a_refusal_before_the_body_is_read_is_marked_safe_to_send_again(
    tmp_path: Path,
) -> None:
    async def scenario() -> None:
        app = _app(tmp_path)
        first = await _holding(app, 8 * KIB)

        refused = await _Call(app, declared=4 * KIB).answered()

        assert refused.status == 503
        assert refused.headers["x-nova-admission"] == "busy"
        await _release(first)

    asyncio.run(scenario())


def test_the_refusal_carries_the_security_headers(tmp_path: Path) -> None:
    async def scenario() -> None:
        app = _app(tmp_path)
        first = await _holding(app, 8 * KIB)

        refused = await _Call(app, declared=4 * KIB).answered()

        assert refused.headers["x-content-type-options"] == "nosniff"
        await _release(first)

    asyncio.run(scenario())


def test_the_credential_is_checked_before_the_budget(tmp_path: Path) -> None:
    async def scenario() -> None:
        app = _app(tmp_path)
        first = await _holding(app, 8 * KIB)

        # No declared length: the credential check answers before any body is read.
        stranger = _Call(app, headers={"content-type": "application/json"})
        await stranger.answered()

        assert stranger.status == 401
        assert stranger.reads == 0
        await _release(first)

    asyncio.run(scenario())


# ---------- what the budget gives back, and what it never refuses ----------


def test_bytes_are_given_back_when_the_request_ends(tmp_path: Path) -> None:
    async def scenario() -> None:
        app = _app(tmp_path)
        first = await _holding(app, 8 * KIB)
        await first.finish()
        hung_up = await _holding(app, 8 * KIB)
        await _release(hung_up)

        again = await _Call(app, declared=CAP).finish(_query(CAP))

        assert again.status == 200, again.body

    asyncio.run(scenario())


def test_a_request_is_never_refused_for_its_own_size(tmp_path: Path) -> None:
    """With nothing else in hand a body is served, though it is over the budget."""

    async def scenario() -> None:
        app = _app(tmp_path, budget=2 * KIB)

        served = await _Call(app, declared=CAP).finish(_query(CAP))

        assert served.status == 200, served.body

    asyncio.run(scenario())


def test_only_bytes_received_are_counted(tmp_path: Path) -> None:
    """A declared length reserves nothing: a silent sender keeps nobody out."""

    async def scenario() -> None:
        app = _app(tmp_path)
        silent = [_Call(app, declared=CAP) for _ in range(5)]
        await asyncio.sleep(0.2)

        served = await _Call(app, declared=CAP).finish(_query(CAP))

        assert served.status == 200, served.body
        for call in silent:
            await _release(call)

    asyncio.run(scenario())


def test_the_per_request_cap_still_answers_413_first(tmp_path: Path) -> None:
    async def scenario() -> None:
        app = _app(tmp_path)
        first = await _holding(app, 8 * KIB)

        over = await _Call(app, declared=CAP + 1).answered()

        assert over.status == 413
        await _release(first)

    asyncio.run(scenario())


def test_the_otlp_routes_are_counted_too(tmp_path: Path) -> None:
    """They read their own body, so the refusal comes while the handler reads."""

    async def scenario() -> None:
        app = _app(tmp_path)
        first = await _holding(app, 8 * KIB)
        document = b'{"resourceSpans": []}'

        refused = await _Call(app, "/api/otlp/v1/traces").finish(
            document + b" " * (4 * KIB)
        )

        assert refused.status == 503
        assert refused.headers["retry-after"] == "5"
        await _release(first)

    asyncio.run(scenario())


def test_zero_switches_the_budget_off(tmp_path: Path) -> None:
    async def scenario() -> None:
        app = _app(tmp_path, budget=0)
        held = [await _holding(app, 8 * KIB) for _ in range(4)]

        served = await _Call(app, declared=CAP).finish(_query(CAP))

        assert served.status == 200, served.body
        for call in held:
            await _release(call)

    asyncio.run(scenario())


# ---------- the setting ----------


def test_the_default_is_64_mib_on_a_shared_server_and_off_on_a_local_one() -> None:
    assert inflight_bodies.DEFAULT_MAX_INFLIGHT_BODY_BYTES == 64 * MIB
    assert inflight_bodies.max_inflight_body_bytes(None, shared=True) == 64 * MIB
    assert inflight_bodies.max_inflight_body_bytes(None, shared=False) == 0


def test_the_environment_sets_it_for_both_kinds_of_server(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(ENV, "2048")

    assert inflight_bodies.max_inflight_body_bytes(None, shared=True) == 2048
    assert inflight_bodies.max_inflight_body_bytes(None, shared=False) == 2048


def test_an_explicit_value_wins_and_zero_is_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ENV, "2048")

    assert inflight_bodies.max_inflight_body_bytes(4096, shared=True) == 4096
    assert inflight_bodies.max_inflight_body_bytes(0, shared=True) == 0
    monkeypatch.setenv(ENV, "0")
    assert inflight_bodies.max_inflight_body_bytes(None, shared=True) == 0


@pytest.mark.parametrize("raw", ["many", "-5", "1.5"])
def test_an_unusable_value_falls_back_to_the_default_and_says_so(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, raw: str
) -> None:
    monkeypatch.setenv(ENV, raw)

    with caplog.at_level("WARNING"):
        shared = inflight_bodies.max_inflight_body_bytes(None, shared=True)
        local = inflight_bodies.max_inflight_body_bytes(None, shared=False)

    assert shared == 64 * MIB and local == 0
    assert ENV in caplog.text


def test_a_loopback_server_has_no_budget_unless_one_is_set(tmp_path: Path) -> None:
    """The existing local setup is unchanged: four large bodies at once are all served."""

    async def scenario() -> None:
        app = _app(tmp_path, budget=None, loopback_bind=True)
        held = [await _holding(app, 8 * KIB) for _ in range(4)]

        served = await _Call(app, declared=CAP).finish(_query(CAP))

        assert served.status == 200, served.body
        for call in held:
            await _release(call)

    asyncio.run(scenario())


def test_a_shared_server_gets_the_default_budget(tmp_path: Path) -> None:
    app = _app(tmp_path, budget=None, loopback_bind=False)

    assert app.state.max_inflight_body_bytes == 64 * MIB
    assert _app(tmp_path, budget=None, loopback_bind=True).state.max_inflight_body_bytes == 0
