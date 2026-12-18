"""The limit on ``GET /api/diff`` requests answered at once (issue #270).

A shared server answers up to the limit; a further request is refused with 503
and ``Retry-After`` before anything is loaded. A place is free again once a
request has ended, however it ended: answered, refused, failed, abandoned by its
client mid-stream, or cancelled. A local loopback server has no default limit,
and ``nova diff`` has none.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import threading
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric.diff._engine import CapsuleFileError, DiffEngine
from novafabric.serve import json_stream
from novafabric.serve.app import create_app
from novafabric.serve.diff_limits import (
    DEFAULT_MAX_DIFF_CONCURRENCY,
    ENV_MAX_DIFF_CONCURRENCY,
    max_diff_concurrency,
)

TOKEN = "test-token-1234567890abcdef"
PROXIED = {"x-forwarded-for": "10.0.0.7"}


@pytest.fixture(autouse=True)
def _no_limit_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(ENV_MAX_DIFF_CONCURRENCY, raising=False)
    monkeypatch.delenv("NOVA_OIDC_ISSUER", raising=False)
    monkeypatch.delenv("NOVA_OIDC_CLIENT_ID", raising=False)


def _app(tmp_path: Path, **kwargs: Any) -> Any:
    for name, reply in (("run-a", "before"), ("run-b", "after")):
        cap = tmp_path / "runs" / name
        cap.mkdir(parents=True, exist_ok=True)
        (cap / "capsule.yaml").write_text(f"run_id: {name}\n")
        (cap / "env.lock").write_text("")
        (cap / "tool-calls.jsonl").write_text("")
        (cap / "model-calls.jsonl").write_text(
            "".join(
                json.dumps(
                    {
                        "model_call_id": f"mc-{i}",
                        "gen_ai.response.choices": [{"message": {"content": reply}}],
                    }
                )
                + "\n"
                for i in range(20)
            )
        )
    return create_app(
        token=TOKEN, capsule_dir=tmp_path / "runs", db_path=tmp_path / "registry.db",
        static_dir=None, **kwargs,
    )


class Answer:
    def __init__(self) -> None:
        self.status = 0
        self.headers: dict[str, str] = {}
        self.body = b""
        self.chunks = 0

    def json(self) -> Any:
        return json.loads(self.body)


async def _get(
    app: Any,
    *,
    run_b: str = "run-b",
    headers: dict[str, str] | None = None,
    token: str | None = TOKEN,
    spec_version: str = "2.3",
    on_first_chunk: Callable[[], Awaitable[None]] | None = None,
    into: Answer | None = None,
) -> Answer:
    """One ``GET /api/diff`` spoken to the app in ASGI, as a server would.

    With *on_first_chunk* the client runs it while the body is still being sent
    and then goes away: an ``http.disconnect`` message (ASGI 2.3), or a failing
    ``send`` (ASGI 2.4). *into* keeps what arrived when the app raises.
    """
    sent = {"host": "127.0.0.1:4321", **(headers or {})}
    if token:
        sent["authorization"] = f"Bearer {token}"
    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": spec_version},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/api/diff",
        "raw_path": b"/api/diff",
        "query_string": f"run_a=run-a&run_b={run_b}".encode(),
        "root_path": "",
        "headers": [(k.encode(), v.encode()) for k, v in sent.items()],
        "client": ("127.0.0.1", 50000),
        "server": ("127.0.0.1", 4321),
    }
    answer = into if into is not None else Answer()
    gone = asyncio.Event()
    asked = False

    async def receive() -> dict[str, Any]:
        nonlocal asked
        if not asked:
            asked = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await gone.wait()
        return {"type": "http.disconnect"}

    async def send(message: dict[str, Any]) -> None:
        if message["type"] == "http.response.start":
            answer.status = message["status"]
            answer.headers = {k.decode(): v.decode() for k, v in message["headers"]}
            return
        if gone.is_set():
            if spec_version == "2.4":
                raise OSError("client went away")
            return
        answer.body += message.get("body", b"")
        answer.chunks += 1
        if on_first_chunk is not None and message.get("more_body"):
            await on_first_chunk()
            gone.set()
            if spec_version == "2.4":
                raise OSError("client went away")

    await app(scope, receive, send)
    return answer


class Held:
    """Makes ``DiffEngine.compare`` wait until the test lets it go."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.go = threading.Event()
        self.entered = 0
        self.left = 0
        compare = DiffEngine.compare

        def held(engine: DiffEngine, *args: Any, **kwargs: Any) -> Any:
            self.entered += 1
            try:
                assert self.go.wait(20), "the test never let the comparison go"
                return compare(engine, *args, **kwargs)
            finally:
                self.left += 1

        monkeypatch.setattr(DiffEngine, "compare", held)

    async def until(self, count: int) -> None:
        async with asyncio.timeout(20):
            while self.entered < count:
                await asyncio.sleep(0.01)


async def _while_running(
    app: Any, held: Held, running: int, **kwargs: Any
) -> tuple[Answer, list[Answer]]:
    """One more request while *running* comparisons are held, and their answers."""
    first = [asyncio.create_task(_get(app, **kwargs)) for _ in range(running)]
    await held.until(running)
    further = asyncio.create_task(_get(app, **kwargs))
    async with asyncio.timeout(20):
        # Refused at once, or else it reaches the engine too.
        while not further.done() and held.entered <= running:
            await asyncio.sleep(0.01)
    held.go.set()
    return await further, await asyncio.gather(*first)


# ---------- the setting ----------


def test_the_default_limit_is_two_on_a_shared_server_and_none_on_a_local_one() -> None:
    assert DEFAULT_MAX_DIFF_CONCURRENCY == 2
    assert max_diff_concurrency() == 2
    assert max_diff_concurrency(shared=False) is None
    assert max_diff_concurrency(7, shared=False) == 7


def test_the_environment_sets_the_limit_and_an_argument_overrides_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(ENV_MAX_DIFF_CONCURRENCY, "5")
    assert max_diff_concurrency(shared=False) == 5
    assert max_diff_concurrency(1) == 1


@pytest.mark.parametrize("raw", ["many", "0", "-3", "1.5"])
def test_an_unusable_environment_value_is_said_and_the_default_used(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, raw: str
) -> None:
    monkeypatch.setenv(ENV_MAX_DIFF_CONCURRENCY, raw)
    with caplog.at_level(logging.WARNING):
        assert max_diff_concurrency(shared=False) == 2
    assert ENV_MAX_DIFF_CONCURRENCY in caplog.text


# ---------- admission ----------


def test_one_more_than_the_limit_is_503_with_retry_after(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _app(tmp_path)
    held = Held(monkeypatch)

    further, first = asyncio.run(_while_running(app, held, 2))

    assert [a.status for a in first] == [200, 200]
    assert further.status == 503
    assert further.headers["retry-after"] == "5"
    detail = further.json()["detail"]
    for part in (
        "limit of 2 comparisons", "--max-diff-concurrency", ENV_MAX_DIFF_CONCURRENCY,
        "nova diff run-a run-b",
    ):
        assert part in detail, detail
    assert held.entered == 2, "the refused comparison was loaded"


@pytest.mark.parametrize("limit", [1, 3])
def test_an_explicit_limit_is_honoured_on_a_local_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, limit: int
) -> None:
    app = _app(tmp_path, loopback_bind=True, max_diff_concurrency=limit)
    held = Held(monkeypatch)

    further, first = asyncio.run(_while_running(app, held, limit))

    assert [a.status for a in first] == [200] * limit
    assert further.status == 503


def test_a_local_server_has_no_default_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _app(tmp_path, loopback_bind=True)
    held = Held(monkeypatch)

    further, first = asyncio.run(_while_running(app, held, 2))

    assert [a.status for a in [*first, further]] == [200, 200, 200]


def test_a_proxied_request_to_a_local_server_gets_the_default_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _app(tmp_path, loopback_bind=True)
    held = Held(monkeypatch)

    further, first = asyncio.run(_while_running(app, held, 2, headers=PROXIED))

    assert [a.status for a in first] == [200, 200]
    assert further.status == 503


def test_a_listed_host_gives_a_loopback_server_the_default_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _app(tmp_path, loopback_bind=True, allowed_hosts=["dash.example.test"])
    held = Held(monkeypatch)

    further, first = asyncio.run(_while_running(app, held, 2))

    assert [a.status for a in first] == [200, 200]
    assert further.status == 503


def test_without_a_credential_the_answer_is_401_even_when_busy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _app(tmp_path, max_diff_concurrency=1)
    held = Held(monkeypatch)

    async def scenario() -> tuple[Answer, Answer]:
        first = asyncio.create_task(_get(app))
        await held.until(1)
        anonymous = await _get(app, token=None)
        held.go.set()
        return anonymous, await first

    anonymous, first = asyncio.run(scenario())

    assert (anonymous.status, first.status) == (401, 200)


# ---------- the place is free again ----------


@pytest.mark.parametrize(
    ("failure", "status"),
    [
        (CapsuleFileError("capsule.yaml", "not a mapping"), 422),
        (RuntimeError("boom"), 500),
    ],
)
def test_a_failed_comparison_frees_its_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: Exception, status: int
) -> None:
    app = _app(tmp_path, max_diff_concurrency=1)
    failed = Answer()

    async def scenario() -> int:
        with monkeypatch.context() as broken:

            def fail(*_: object, **__: object) -> None:
                raise failure

            broken.setattr(DiffEngine, "compare", fail)
            # An unhandled error is re-raised to the server after the 500.
            with contextlib.suppress(RuntimeError):
                await _get(app, into=failed)
        return (await _get(app)).status

    after = asyncio.run(scenario())

    assert (failed.status, after) == (status, 200)


def test_a_refused_comparison_frees_its_place(tmp_path: Path) -> None:
    app = _app(tmp_path, max_diff_concurrency=1, max_diff_calls=1)

    async def scenario() -> list[int]:
        return [(await _get(app)).status, (await _get(app)).status]

    assert asyncio.run(scenario()) == [413, 413]


def test_an_unknown_run_frees_its_place(tmp_path: Path) -> None:
    app = _app(tmp_path, max_diff_concurrency=1)

    async def scenario() -> list[int]:
        return [(await _get(app, run_b="absent")).status, (await _get(app)).status]

    assert asyncio.run(scenario()) == [404, 200]


@pytest.mark.parametrize("spec_version", ["2.3", "2.4"])
def test_the_place_is_held_while_streaming_and_freed_when_the_client_goes_away(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, spec_version: str
) -> None:
    monkeypatch.setattr(json_stream, "CHUNK_BYTES", 64)
    app = _app(tmp_path, max_diff_concurrency=1)
    during: list[int] = []
    abandoned = Answer()

    async def another() -> None:
        during.append((await _get(app)).status)

    async def scenario() -> Answer:
        # ASGI 2.4 reports the lost client to the server as an exception.
        with contextlib.suppress(Exception):
            await _get(app, spec_version=spec_version, on_first_chunk=another, into=abandoned)
        return await _get(app)

    after = asyncio.run(scenario())

    assert during == [503]
    received, whole = len(abandoned.body), int(abandoned.headers["content-length"])
    assert 0 < received < whole, "the client did not go away in the middle of the body"
    assert after.status == 200
    assert len(after.body) == int(after.headers["content-length"])
    assert after.chunks > 2


def test_a_cancelled_request_frees_its_place_only_when_its_work_has_ended(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _app(tmp_path, max_diff_concurrency=1)
    held = Held(monkeypatch)

    async def scenario() -> tuple[int, int]:
        cancelled = asyncio.create_task(_get(app))
        await held.until(1)
        cancelled.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await cancelled
        # The thread is still comparing, so its memory is still in use.
        while_working = (await _get(app)).status
        held.go.set()
        async with asyncio.timeout(20):
            while held.left < 1:
                await asyncio.sleep(0.01)
        after = await _get(app)
        while after.status == 503:  # the abandoned work may still be finishing
            await asyncio.sleep(0.01)
            after = await _get(app)
        return while_working, after.status

    assert asyncio.run(asyncio.wait_for(scenario(), 30)) == (503, 200)


# ---------- the command ----------


@pytest.mark.parametrize(("args", "expected"), [([], None), (["--max-diff-concurrency", "4"], 4)])
def test_nova_serve_passes_the_limit_to_the_app(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, args: list[str], expected: int | None
) -> None:
    import uvicorn

    from novafabric.cli.main import app as cli
    from novafabric.serve import app as serve_app

    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: None)
    seen: dict[str, Any] = {}
    real = serve_app.create_app

    def spy(**kwargs: Any) -> Any:
        seen.update(kwargs)
        return real(**kwargs)

    monkeypatch.setattr(serve_app, "create_app", spy)
    result = CliRunner().invoke(cli, ["serve", "--experimental", "--no-browser", *args])

    assert result.exit_code == 0, result.output
    assert seen["max_diff_concurrency"] == expected
