"""How many request-body bytes ``nova server`` holds at once.

The per-request caps bound one body; these budgets bound all the bodies in hand
together. Requests are driven straight into the app, so that one of them can be
held half-sent while another arrives.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
import yaml

pytest.importorskip("fastapi")

from novafabric.server import api_keys, body_budget, deps  # noqa: E402
from novafabric.server.app import create_app  # noqa: E402
from novafabric.server.config import ServerConfig, load_config  # noqa: E402

TOKEN = "local-token-" + "a" * 32
KIB = 1024
MIB = 1024 * KIB
CAP = 8 * KIB
BUDGET = 10 * KIB
AUTH = {"authorization": f"Bearer {TOKEN}"}
JSON = {**AUTH, "content-type": "application/json"}
FORM = {**AUTH, "content-type": "multipart/form-data; boundary=BB"}
BULK = "/v0/capsules/bulk-delete"
UPLOAD = "/v0/capsules"
ANONYMOUS = "/v0/auth/device/code"
BODY_ENV = "NOVAFABRIC_SERVER_MAX_INFLIGHT_BODY_BYTES"
UPLOAD_ENV = "NOVAFABRIC_SERVER_INGEST_MAX_INFLIGHT_UPLOAD_BYTES"


def _app(tmp_path: Path, *, upload_budget: int = BUDGET, **settings: Any) -> Any:
    values: dict[str, Any] = {
        "db_path": str(tmp_path / "server.db"),
        "max_body_bytes": CAP,
        "max_inflight_body_bytes": BUDGET,
        "ingest": {"max_upload_bytes": CAP, "max_inflight_upload_bytes": upload_budget},
        "demo_device_grant": True,
        **settings,
    }
    config = ServerConfig.model_validate(values)
    config.local_token = TOKEN
    app = create_app(config)
    (tmp_path / "runs").mkdir(exist_ok=True)
    app.dependency_overrides[deps.get_capsule_dir] = lambda: tmp_path / "runs"
    return app


class _Call:
    """One request whose body the test hands over piece by piece."""

    def __init__(
        self,
        app: Any,
        path: str,
        headers: dict[str, str],
        *,
        declared: int | None = None,
        method: str = "POST",
    ) -> None:
        raw = {"host": "127.0.0.1", **headers}
        if declared is None:
            raw["transfer-encoding"] = "chunked"
        else:
            raw["content-length"] = str(declared)
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": method,
            "scheme": "http",
            "path": path,
            "raw_path": path.encode(),
            "query_string": b"",
            "root_path": "",
            "headers": [(k.encode(), v.encode()) for k, v in raw.items()],
            "client": ("127.0.0.1", 50000),
            "server": ("127.0.0.1", 7433),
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
        await self._until(self._idle.wait())

    async def finish(self, chunk: bytes = b"") -> "_Call":
        self._in.put_nowait({"type": "http.request", "body": chunk, "more_body": False})
        return await self.answered()

    def hang_up(self) -> None:
        self._in.put_nowait({"type": "http.disconnect"})

    async def answered(self) -> "_Call":
        await asyncio.wait_for(asyncio.shield(self.task), 20)
        return self

    async def _until(self, event: Any) -> None:
        waiter = asyncio.ensure_future(event)
        done, _ = await asyncio.wait(
            {waiter, self.task}, timeout=20, return_when=asyncio.FIRST_COMPLETED
        )
        waiter.cancel()
        assert done, "the app neither took the piece nor answered"

    @property
    def body(self) -> Any:
        return json.loads(bytes(self._out))


def _bulk(size: int) -> bytes:
    body = b'{"run_ids": ["x"], "dry_run": true}'
    return body + b" " * (size - len(body))


def _form(size: int) -> bytes:
    head = (
        b'--BB\r\nContent-Disposition: form-data; name="capsule"; filename="c.zip"\r\n\r\n'
    )
    tail = b"\r\n--BB--\r\n"
    return head + b"z" * (size - len(head) - len(tail)) + tail


async def _served(app: Any, path: str, headers: dict[str, str], body: bytes) -> "_Call":
    return await _Call(app, path, headers, declared=len(body)).finish(body)


async def _holding(app: Any, path: str, headers: dict[str, str], size: int) -> "_Call":
    """A request the server has read *size* bytes of and is waiting for more."""
    call = _Call(app, path, headers)
    await call.feed(_bulk(size) if path != UPLOAD else _form(size))
    assert call.status == 0
    return call


# ---------- the refusal ----------


def test_a_body_beyond_the_budget_is_answered_503_with_retry_after(tmp_path: Path) -> None:
    async def scenario() -> None:
        app = _app(tmp_path)
        first = await _holding(app, BULK, JSON, 6 * KIB)

        second = await _Call(app, BULK, JSON, declared=6 * KIB).answered()

        assert second.status == 503
        assert second.headers["retry-after"] == "5"
        assert second.reads == 0, "a declared length that does not fit is not read"
        error = second.body["error"]
        assert error["code"] == "server_busy"
        assert error["details"]["limit_bytes"] == BUDGET
        assert "max_inflight_body_bytes" in error["message"]
        assert BODY_ENV in error["message"]

        assert (await first.finish()).status != 503
        assert (await _served(app, BULK, JSON, _bulk(6 * KIB))).status != 503

    asyncio.run(scenario())


def test_a_body_of_unknown_length_is_refused_as_it_is_read(tmp_path: Path) -> None:
    async def scenario() -> None:
        app = _app(tmp_path)
        first = await _holding(app, BULK, JSON, 6 * KIB)
        second = _Call(app, BULK, JSON)
        await second.feed(b" " * (3 * KIB))
        assert second.status == 0

        await second.finish(b" " * (3 * KIB))

        assert second.status == 503
        assert second.headers["retry-after"] == "5"
        assert (await first.finish()).status != 503

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("path", "settings"),
    [("/scim/v2/Users", {"scim": {"enabled": True}}), ("/v0/assets", {})],
    ids=["route-reads-its-own-body", "framework-reads-the-body"],
)
def test_the_refusal_is_503_whoever_reads_the_body(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path: str, settings: dict[str, Any]
) -> None:
    monkeypatch.setenv("NOVAFABRIC_SCIM_TOKEN", TOKEN)

    async def scenario() -> None:
        app = _app(tmp_path, **settings)
        first = await _holding(app, BULK, JSON, 8 * KIB)

        second = await _Call(app, path, JSON).finish(b" " * (4 * KIB))

        assert second.status == 503, second.body
        first.hang_up()
        await first.answered()

    asyncio.run(scenario())


# ---------- the mark that says a retry is safe ----------


def test_a_refusal_before_the_body_is_read_is_marked(tmp_path: Path) -> None:
    async def scenario() -> None:
        app = _app(tmp_path)
        first = await _holding(app, BULK, JSON, 8 * KIB)

        refused = await _Call(app, BULK, JSON, declared=4 * KIB).answered()

        assert refused.status == 503
        assert refused.headers["x-nova-admission"] == "busy"
        first.hang_up()
        await first.answered()

    asyncio.run(scenario())


def test_a_refusal_while_the_framework_reads_is_marked_and_nothing_ran(
    tmp_path: Path,
) -> None:
    ran: list[str] = []

    def capsule_dir() -> Path:  # a dependency: resolved only after the body is read
        ran.append("dependency")
        return tmp_path / "runs"

    async def scenario() -> None:
        app = _app(tmp_path)
        app.dependency_overrides[deps.get_capsule_dir] = capsule_dir
        first = await _holding(app, BULK, JSON, 8 * KIB)

        refused = await _Call(app, BULK, JSON).finish(_bulk(4 * KIB))

        assert refused.status == 503
        assert refused.headers["x-nova-admission"] == "busy"
        assert ran == []
        first.hang_up()
        await first.answered()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "path", ["/scim/v2/Users", "/scim/v2/Groups"], ids=["users", "groups"]
)
def test_a_refusal_inside_a_handler_is_not_marked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    """These handlers read the body themselves, so they have already started."""
    monkeypatch.setenv("NOVAFABRIC_SCIM_TOKEN", TOKEN)

    async def scenario() -> None:
        app = _app(tmp_path, scim={"enabled": True})
        first = await _holding(app, BULK, JSON, 8 * KIB)

        refused = await _Call(app, path, JSON).finish(b" " * (4 * KIB))

        assert refused.status == 503
        assert refused.headers["retry-after"] == "5"
        assert "x-nova-admission" not in refused.headers
        first.hang_up()
        await first.answered()

    asyncio.run(scenario())


def test_the_credential_is_checked_before_the_budget(tmp_path: Path) -> None:
    async def scenario() -> None:
        app = _app(tmp_path)
        first = await _holding(app, BULK, JSON, 8 * KIB)

        stranger = await _Call(
            app, BULK, {"content-type": "application/json"}, declared=8 * KIB
        ).answered()

        assert stranger.status == 401
        first.hang_up()
        await first.answered()

    asyncio.run(scenario())


# ---------- what does not count ----------


def test_only_bytes_received_are_counted(tmp_path: Path) -> None:
    """A declared length reserves nothing: a silent sender keeps nobody out."""

    async def scenario() -> None:
        app = _app(tmp_path)
        silent = [_Call(app, BULK, JSON, declared=CAP) for _ in range(5)]
        await asyncio.sleep(0.2)

        assert (await _served(app, BULK, JSON, _bulk(CAP))).status != 503

        for call in silent:
            call.hang_up()
            await call.answered()

    asyncio.run(scenario())


def test_a_request_without_a_body_is_served_when_the_budget_is_full(tmp_path: Path) -> None:
    async def scenario() -> None:
        app = _app(tmp_path)
        first = await _holding(app, BULK, JSON, 8 * KIB)
        second = await _holding(app, BULK, JSON, 2 * KIB)

        listed = await _Call(app, UPLOAD, AUTH, declared=0, method="GET").finish()

        assert listed.status == 200
        for call in (first, second):
            call.hang_up()
            await call.answered()

    asyncio.run(scenario())


def test_uploads_and_other_bodies_have_their_own_budgets(tmp_path: Path) -> None:
    async def scenario() -> None:
        app = _app(tmp_path)
        other = await _holding(app, BULK, JSON, 8 * KIB)

        upload = await _holding(app, UPLOAD, FORM, 8 * KIB)
        refused = await _served(app, UPLOAD, FORM, _form(4 * KIB))

        assert refused.status == 503
        assert "max_inflight_upload_bytes" in refused.body["error"]["message"]
        assert UPLOAD_ENV in refused.body["error"]["message"]
        for call in (other, upload):
            call.hang_up()
            await call.answered()
        assert (await _served(app, UPLOAD, FORM, _form(4 * KIB))).status != 503

    asyncio.run(scenario())


def test_callers_without_a_credential_cannot_fill_the_others_budget(tmp_path: Path) -> None:
    async def scenario() -> None:
        app = _app(tmp_path)
        anonymous = {"content-type": "application/json"}
        first = await _holding(app, ANONYMOUS, anonymous, 8 * KIB)

        assert (await _served(app, BULK, JSON, _bulk(CAP))).status != 503
        refused = await _served(app, ANONYMOUS, anonymous, _bulk(4 * KIB))
        assert refused.status == 503

        first.hang_up()
        await first.answered()

    asyncio.run(scenario())


# ---------- never a dead end, never a lost place ----------


def test_bodies_arriving_together_are_not_all_refused(tmp_path: Path) -> None:
    """The one that does not fit gives its room back before the next is judged."""

    async def scenario() -> None:
        app = _app(tmp_path)
        first = await _holding(app, BULK, JSON, 4 * KIB)
        second = await _holding(app, BULK, JSON, 4 * KIB)

        finished = await asyncio.gather(
            first.finish(b" " * (4 * KIB)), second.finish(b" " * (4 * KIB))
        )

        assert sorted(call.status == 503 for call in finished) == [False, True]

    asyncio.run(scenario())


@pytest.mark.parametrize("framing", ["declared", "chunked"])
def test_a_request_alone_is_served_even_when_larger_than_the_budget(
    tmp_path: Path, framing: str
) -> None:
    async def scenario() -> None:
        app = _app(tmp_path, max_inflight_body_bytes=KIB)
        body = _bulk(4 * KIB)
        call = _Call(app, BULK, JSON, declared=len(body) if framing == "declared" else None)

        await call.finish(body)

        assert call.status not in (0, 413, 503)

    asyncio.run(scenario())


def test_zero_switches_a_budget_off(tmp_path: Path) -> None:
    async def scenario() -> None:
        app = _app(tmp_path, max_inflight_body_bytes=0, upload_budget=0)
        held = [await _holding(app, BULK, JSON, 8 * KIB) for _ in range(3)]

        assert (await _served(app, BULK, JSON, _bulk(CAP))).status != 503

        for call in held:
            call.hang_up()
            await call.answered()

    asyncio.run(scenario())


@pytest.mark.parametrize("ending", ["hang_up", "cancel", "bad_body", "over_cap"])
def test_the_room_is_given_back_however_the_request_ends(tmp_path: Path, ending: str) -> None:
    async def scenario() -> None:
        app = _app(tmp_path)
        call = await _holding(app, BULK, JSON, 8 * KIB)

        if ending == "hang_up":
            call.hang_up()
            await call.answered()
        elif ending == "cancel":
            call.task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await call.task
        elif ending == "bad_body":
            await call.finish(b"}")
        else:
            await call.finish(b" " * KIB)
            assert call.status == 413

        assert (await _served(app, BULK, JSON, _bulk(CAP))).status != 503

    asyncio.run(scenario())


def test_an_over_cap_body_is_still_413_while_the_server_is_busy(tmp_path: Path) -> None:
    async def scenario() -> None:
        app = _app(tmp_path)
        first = await _holding(app, BULK, JSON, 8 * KIB)

        over = await _Call(app, BULK, JSON, declared=CAP + 1).answered()

        assert over.status == 413
        first.hang_up()
        await first.answered()

    asyncio.run(scenario())


# ---------- one caller's share ----------


def _key(tmp_path: Path, owner: str) -> dict[str, str]:
    key, _ = api_keys.create_key(owner, ["admin"], actor="t", db_path=tmp_path / "server.db")
    return {"authorization": f"Bearer {key}", "content-type": "application/json"}


@pytest.mark.parametrize("declared", [True, False])
def test_one_caller_cannot_take_the_whole_total(tmp_path: Path, declared: bool) -> None:
    async def scenario() -> None:
        app = _app(tmp_path)
        one, other = _key(tmp_path, "one"), _key(tmp_path, "other")
        share = BUDGET * 3 // 4
        first = await _holding(app, BULK, one, 5 * KIB)

        # The total has room for it; the caller's share has not.
        if declared:
            second = await _Call(app, BULK, one, declared=3 * KIB).answered()
        else:
            second = await _Call(app, BULK, one).finish(_bulk(3 * KIB))

        assert second.status == 503
        assert second.body["error"]["details"]["limit_bytes"] == share
        assert "this caller" in second.body["error"]["message"]
        assert (await _served(app, BULK, other, _bulk(3 * KIB))).status != 503

        assert (await first.finish()).status != 503
        assert (await _served(app, BULK, one, _bulk(3 * KIB))).status != 503

    asyncio.run(scenario())


def test_a_callers_only_request_is_not_held_to_the_share(tmp_path: Path) -> None:
    async def scenario() -> None:
        app = _app(tmp_path)
        one = _key(tmp_path, "one")

        assert (await _served(app, BULK, one, _bulk(CAP))).status != 503

    asyncio.run(scenario())


def test_the_local_token_has_no_share(tmp_path: Path) -> None:
    async def scenario() -> None:
        app = _app(tmp_path)
        first = await _holding(app, BULK, JSON, 5 * KIB)

        assert (await _served(app, BULK, JSON, _bulk(3 * KIB))).status != 503
        assert (await first.finish()).status != 503

    asyncio.run(scenario())


# ---------- settings ----------


def test_the_default_budgets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(BODY_ENV, raising=False)
    monkeypatch.delenv(UPLOAD_ENV, raising=False)

    config = ServerConfig()

    assert config.max_inflight_body_bytes == 64 * MIB
    assert config.ingest.max_inflight_upload_bytes == 1024 * MIB
    assert config.max_inflight_body_bytes >= config.max_body_bytes
    assert config.ingest.max_inflight_upload_bytes >= config.ingest.max_upload_bytes


def test_the_environment_wins_over_the_config_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "server.yaml"
    path.write_text(
        yaml.safe_dump(
            {"max_inflight_body_bytes": 111, "ingest": {"max_inflight_upload_bytes": 222}}
        )
    )
    from_file = load_config(path, strict=True)
    monkeypatch.setenv(BODY_ENV, "333")
    monkeypatch.setenv(UPLOAD_ENV, "444")
    from_env = load_config(path, strict=True)

    assert (from_file.max_inflight_body_bytes, from_file.ingest.max_inflight_upload_bytes) == (
        111,
        222,
    )
    assert (from_env.max_inflight_body_bytes, from_env.ingest.max_inflight_upload_bytes) == (
        333,
        444,
    )


@pytest.mark.parametrize("name", [BODY_ENV, UPLOAD_ENV])
def test_a_negative_budget_is_refused(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(name, "-1")

    with pytest.raises(ValueError, match="max_inflight"):
        ServerConfig()


# ---------- a sender that stops ----------


def test_a_body_that_stops_arriving_gives_its_room_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(body_budget, "BODY_IDLE_S", 0.2)

    async def scenario() -> None:
        app = _app(tmp_path)
        stalled = await _holding(app, BULK, JSON, 6 * KIB)

        await stalled.answered()

        assert stalled.status == 503
        assert stalled.body["error"]["code"] == "body_stalled"
        assert (await _served(app, BULK, JSON, _bulk(6 * KIB))).status != 503

    asyncio.run(scenario())


def test_a_body_that_keeps_arriving_is_not_timed_as_a_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(body_budget, "BODY_IDLE_S", 2.0)

    async def scenario() -> None:
        app = _app(tmp_path)
        call = await _holding(app, BULK, JSON, KIB)
        for _ in range(3):
            await asyncio.sleep(0.8)  # together longer than the idle limit
            await call.feed(b" " * KIB)

        await call.finish()

        assert call.status != 503

    asyncio.run(scenario())


# ---------- with rate limits ----------


def test_a_busy_refusal_spends_a_rate_limit_token(tmp_path: Path) -> None:
    """Documented: a refused request still costs a token, so re-sending is bounded."""

    async def scenario() -> None:
        slow = {"rate": 0.001, "burst": 4}
        app = _app(tmp_path, rate_limits={"enabled": True, "ingest": slow})
        small = _bulk(KIB)
        await _served(app, BULK, JSON, small)  # from here on the token has its bucket
        first = await _holding(app, BULK, JSON, 6 * KIB)  # 1 of 4

        refused = [await _served(app, BULK, JSON, _bulk(6 * KIB)) for _ in range(3)]
        limited = await _served(app, BULK, JSON, _bulk(6 * KIB))

        assert [r.status for r in refused] == [503, 503, 503]
        assert [r.headers["x-ratelimit-remaining"] for r in refused] == ["2", "1", "0"]
        assert limited.status == 429
        await first.finish()

    asyncio.run(scenario())
