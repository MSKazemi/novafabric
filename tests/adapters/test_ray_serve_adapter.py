"""``novafabric.adapters.ray_serve`` (experimental), against stand-ins for Ray Serve."""
from __future__ import annotations

import asyncio
import contextvars
import gc
import inspect
import json
import queue
import sys
import threading
from collections.abc import AsyncIterator, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import jsonschema
import pytest
import yaml

from novafabric.adapters import ray_serve
from novafabric.adapters._tree_digest import NotVerifiable
from novafabric.adapters.ray_serve import EXTENSION_KEY, capture_request, flush

_SCHEMA = (
    Path(__file__).resolve().parents[2]
    / "src" / "novafabric" / "schemas" / "run-capsule.schema.json"
)


def _manifests(store: Path) -> list[dict[str, Any]]:
    assert flush(60)
    schema = json.loads(_SCHEMA.read_text())
    found = [yaml.safe_load(p.read_text()) for p in sorted(store.glob("*/capsule.yaml"))]
    for manifest in found:
        jsonschema.validate(manifest, schema)
    return found


def _fake_serve(monkeypatch: pytest.MonkeyPatch) -> None:
    context = SimpleNamespace(app_name="demo", deployment="Chat", replica_tag="r1")
    fake = SimpleNamespace(
        get_replica_context=lambda: context, get_multiplexed_model_id=lambda: ""
    )
    monkeypatch.setitem(sys.modules, "ray.serve", fake)


def test_concurrent_requests_each_write_a_metadata_only_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_serve(monkeypatch)
    monkeypatch.setattr(ray_serve, "_lost", 0)

    @capture_request("chat", data_dir=tmp_path)
    async def handle(prompt: str) -> str:
        await asyncio.sleep(0)
        return prompt.upper()

    async def both() -> list[str]:
        return await asyncio.gather(handle("payload-one"), handle("payload-two"))

    assert asyncio.run(both()) == ["PAYLOAD-ONE", "PAYLOAD-TWO"]
    manifests = _manifests(tmp_path)
    assert len({m["run_id"] for m in manifests}) == 2
    assert {m["status"] for m in manifests} == {"success"}
    assert manifests[0]["extensions"][EXTENSION_KEY] == {
        "app_name": "demo",
        "deployment": "Chat",
        "replica_id": "r1",
        "multiplexed_model_id": "unknown",
        "request_id": "unknown",
        "configured_model_revision": "unknown",
        "declared_image_digest": "unknown",
        "declared_role": "unknown",
        "outcome_scope": "handler_return",
        "receipts_lost": 0,
    }
    stored = b"".join(p.read_bytes() for p in tmp_path.rglob("*") if p.is_file())
    assert b"payload-" not in stored.lower()


def test_a_failing_request_keeps_its_exception_and_records_the_type_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delitem(sys.modules, "ray.serve", raising=False)

    @capture_request("boom", data_dir=tmp_path)
    def handle() -> None:
        raise RuntimeError("secret detail")

    with pytest.raises(RuntimeError, match="secret detail"):
        handle()
    (manifest,) = _manifests(tmp_path)
    assert manifest["status"] == "failure"
    assert manifest["error"]["type"] == "RuntimeError"
    assert "secret detail" not in yaml.safe_dump(manifest)
    assert manifest["extensions"][EXTENSION_KEY]["deployment"] == "unknown"


def test_a_cancelled_request_is_partial(tmp_path: Path) -> None:
    @capture_request("slow", data_dir=tmp_path)
    async def handle() -> None:
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(handle())
    (manifest,) = _manifests(tmp_path)
    assert manifest["status"] == "partial"


def test_a_capture_failure_never_fails_the_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken() -> None:
        raise OSError("no")

    @capture_request("ok", data_dir=tmp_path)
    def handle() -> int:
        return 7

    monkeypatch.setattr(ray_serve, "_serve_facts", broken)
    assert handle() == 7
    monkeypatch.undo()
    monkeypatch.setattr(ray_serve._PENDING, "put_nowait", lambda _item: broken())
    assert handle() == 7
    assert _manifests(tmp_path) == []


def _facet(manifest: dict[str, Any]) -> dict[str, Any]:
    facet: dict[str, Any] = manifest["extensions"][EXTENSION_KEY]
    return facet


def _outcome(manifest: dict[str, Any]) -> tuple[Any, ...]:
    return (
        manifest["status"],
        (manifest.get("error") or {}).get("type"),
        manifest["metadata"].get("partial_reason"),
    )


async def _chunks(end: str) -> AsyncIterator[bytes]:
    yield b"payload-1"
    yield b"payload-2"
    if end == "error":
        raise ValueError("payload-3")
    if end == "hang":
        await asyncio.Event().wait()


async def _read(stream: AsyncIterator[bytes], end: str) -> list[bytes]:
    """Read *stream* the way Ray Serve does, up to the *end* that is wanted."""
    got: list[bytes] = []

    async def pull() -> None:
        async for chunk in stream:
            got.append(chunk)
            if end == "left" and len(got) == 1:
                return

    task = asyncio.create_task(pull())
    if end == "hang":
        while len(got) < 2:
            await asyncio.sleep(0)
        task.cancel()
    await asyncio.wait({task})
    if not task.cancelled():
        task.exception()
    return got


_ENDS = [
    ("done", 2, ("success", None, None)),
    ("error", 2, ("failure", "ValueError", None)),
    ("hang", 2, ("partial", None, "cancelled")),
    ("left", 1, ("partial", None, "abandoned")),
]


@pytest.mark.parametrize("kind", ["response", "sync-response", "generator"])
@pytest.mark.parametrize(("end", "count", "outcome"), _ENDS)
def test_a_streamed_request_has_the_outcome_of_its_stream(
    tmp_path: Path, kind: str, end: str, count: int, outcome: tuple[Any, ...]
) -> None:
    capture = capture_request("chat", data_dir=tmp_path)

    async def answer(_prompt: str) -> Any:
        return SimpleNamespace(body_iterator=_chunks(end))

    def sync_answer(_prompt: str) -> Any:
        return SimpleNamespace(body_iterator=_chunks(end))

    async def generate(_prompt: str) -> AsyncIterator[bytes]:
        async for chunk in _chunks(end):
            yield chunk

    async def serve_one() -> list[bytes]:
        if kind == "generator":
            got = await _read(capture(generate)("payload-0"), end)
            gc.collect()
            await asyncio.sleep(0.05)  # the loop closes a dropped generator
            return got
        if kind == "response":
            response = await capture(answer)("payload-0")
        else:
            response = capture(sync_answer)("payload-0")
        assert not ray_serve._PENDING.unfinished_tasks  # no receipt before the stream ends
        return await _read(response.body_iterator, end)

    assert asyncio.run(serve_one()) == [b"payload-1", b"payload-2"][:count]
    gc.collect()
    (manifest,) = _manifests(tmp_path)
    assert _outcome(manifest) == outcome
    assert _facet(manifest)["outcome_scope"] == "stream_end"
    stored = b"".join(p.read_bytes() for p in tmp_path.rglob("*") if p.is_file())
    assert b"payload-" not in stored


def test_a_response_nobody_reads_is_abandoned(tmp_path: Path) -> None:
    @capture_request("chat", data_dir=tmp_path)
    def handle() -> Any:
        return SimpleNamespace(body_iterator=_chunks("done"))

    handle()
    gc.collect()
    (manifest,) = _manifests(tmp_path)
    assert _outcome(manifest) == ("partial", None, "abandoned")


def test_a_real_streaming_response_is_sent_unchanged(tmp_path: Path) -> None:
    responses = pytest.importorskip("starlette.responses")

    @capture_request("chat", data_dir=tmp_path)
    async def handle() -> Any:
        return responses.StreamingResponse(iter(["a", "b"]), media_type="text/event-stream")

    async def send_it() -> list[Any]:
        sent: list[Any] = []

        async def send(message: Any) -> None:
            sent.append(message)

        async def receive() -> Any:
            await asyncio.Event().wait()

        await (await handle())({"type": "http"}, receive, send)
        return sent

    sent = asyncio.run(send_it())
    assert b"".join(m.get("body", b"") for m in sent) == b"ab"
    (manifest,) = _manifests(tmp_path)
    assert _outcome(manifest) == ("success", None, None)


def test_a_cancellation_reaches_a_generator_handler(tmp_path: Path) -> None:
    """Ray Serve 2.61.0 throws ``CancelledError`` in at the yield when the client leaves."""
    seen: list[str] = []

    @capture_request("chat", data_dir=tmp_path)
    async def handle() -> AsyncIterator[int]:
        try:
            yield 1
        except asyncio.CancelledError:
            seen.append("cancelled")
            raise

    async def serve_one() -> None:
        stream = handle()
        assert await stream.__anext__() == 1
        with pytest.raises(asyncio.CancelledError):
            await stream.athrow(asyncio.CancelledError())  # type: ignore[attr-defined]

    asyncio.run(serve_one())
    assert seen == ["cancelled"]
    (manifest,) = _manifests(tmp_path)
    assert _outcome(manifest) == ("partial", None, "cancelled")


def test_a_sync_generator_handler(tmp_path: Path) -> None:
    @capture_request("chat", data_dir=tmp_path)
    def handle(count: int) -> Iterator[int]:
        yield from range(count)

    assert inspect.isgeneratorfunction(handle)
    assert list(handle(3)) == [0, 1, 2]
    left = handle(3)
    next(left)
    left.close()
    assert sorted(_outcome(m)[0] for m in _manifests(tmp_path)) == ["partial", "success"]


def test_overlapping_streams_keep_their_own_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    count = 100

    @capture_request("chat", data_dir=tmp_path, request_id=lambda n: f"req-{n}")
    async def handle(number: int) -> AsyncIterator[int]:
        for _ in range(3):
            await asyncio.sleep(0)
            yield number
        if number % 2:
            raise ValueError

    receipts: list[Any] = []
    monkeypatch.setattr(ray_serve, "_enqueue", receipts.append)

    async def read(number: int) -> list[int]:
        got = []
        try:
            async for item in handle(number):
                got.append(item)
        except ValueError:
            pass
        return got

    async def read_all() -> list[list[int]]:
        return await asyncio.gather(*(read(n) for n in range(count)))

    assert asyncio.run(read_all()) == [[n] * 3 for n in range(count)]
    assert sorted((r.facet["request_id"], r.error_type or "") for r in receipts) == sorted(
        (f"req-{n}", "ValueError" if n % 2 else "") for n in range(count)
    )


def test_each_handled_attempt_is_a_receipt_of_the_replica_that_ran_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A client retries with the same id; the second attempt runs on a new replica of a new
    deployment version. Two callers may also send one id: receipts are never merged by it."""
    _fake_serve(monkeypatch)
    context = sys.modules["ray.serve"].get_replica_context()

    @capture_request("chat", data_dir=tmp_path, request_id=lambda request: request["id"])
    async def handle(request: dict[str, str]) -> str:
        if context.replica_tag == "r1":
            raise ConnectionError
        return request["tenant"]

    with pytest.raises(ConnectionError):
        asyncio.run(handle({"id": "same", "tenant": "tenant-a"}))
    context.replica_tag = "r2"
    for tenant in ("tenant-a", "tenant-b"):
        assert asyncio.run(handle({"id": "same", "tenant": tenant})) == tenant

    manifests = _manifests(tmp_path)
    assert len({m["run_id"] for m in manifests}) == 3
    assert {_facet(m)["request_id"] for m in manifests} == {"same"}
    assert sorted((_facet(m)["replica_id"], m["status"]) for m in manifests) == [
        ("r1", "failure"), ("r2", "success"), ("r2", "success"),
    ]
    assert all(m.get("model_call_count", 0) == 0 for m in manifests)
    # Nothing here says that the three belong together or to whom.
    assert all("parent_run_id" not in m for m in manifests)
    stored = b"".join(p.read_bytes() for p in tmp_path.rglob("*") if p.is_file())
    assert b"tenant-" not in stored


def test_interleaved_requests_in_one_replica_keep_their_own_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every request is inside the handler at once; Serve keeps the model id in a ContextVar."""
    _fake_serve(monkeypatch)
    model: contextvars.ContextVar[str] = contextvars.ContextVar("model")
    monkeypatch.setattr(sys.modules["ray.serve"], "get_multiplexed_model_id", model.get)
    count = 40

    class Chat:
        def __init__(self) -> None:
            self.inside = 0
            self.all_inside = asyncio.Event()

        @capture_request(
            "chat", data_dir=tmp_path, request_id=lambda self, req: req.headers["x-request-id"]
        )
        async def __call__(self, req: Any) -> None:
            self.inside += 1
            if self.inside == count:
                self.all_inside.set()
            await self.all_inside.wait()
            if req.number % 2:
                raise ValueError("odd")

    async def serve_all() -> None:
        chat = Chat()

        async def one(number: int) -> None:
            model.set(f"model-{number}")
            headers = {"x-request-id": f"req-{number}", "authorization": "payload-header"}
            await chat(SimpleNamespace(number=number, headers=headers))

        await asyncio.gather(*(one(n) for n in range(count)), return_exceptions=True)

    asyncio.run(serve_all())
    manifests = _manifests(tmp_path)
    assert len({m["run_id"] for m in manifests}) == count
    seen = {
        (f["request_id"], f["multiplexed_model_id"], m["status"])
        for m in manifests
        for f in [m["extensions"][EXTENSION_KEY]]
    }
    assert seen == {
        (f"req-{n}", f"model-{n}", "failure" if n % 2 else "success") for n in range(count)
    }
    stored = b"".join(p.read_bytes() for p in tmp_path.rglob("*") if p.is_file())
    assert b"payload-header" not in stored


@pytest.mark.parametrize("value", [None, "", 7, "two words", "line\n", "x" * 129])
def test_a_request_id_that_is_not_an_identifier_is_unknown(tmp_path: Path, value: Any) -> None:
    @capture_request("chat", data_dir=tmp_path, request_id=lambda: value)
    def handle() -> int:
        return 7

    assert handle() == 7
    (manifest,) = _manifests(tmp_path)
    assert manifest["extensions"][EXTENSION_KEY]["request_id"] == "unknown"


def test_a_failing_request_id_function_does_not_fail_the_request(tmp_path: Path) -> None:
    def broken(_request: str) -> str:
        raise KeyError("payload-one")

    @capture_request("chat", data_dir=tmp_path, request_id=broken)
    def handle(_request: str) -> int:
        return 7

    assert handle("payload-one") == 7
    (manifest,) = _manifests(tmp_path)
    assert manifest["status"] == "success"
    assert manifest["extensions"][EXTENSION_KEY]["request_id"] == "unknown"


class _Again:
    """A body that can be read more than once, as a list wrapped by an application can."""

    def __init__(self, *chunks: bytes, error: Exception | None = None) -> None:
        self.chunks, self.error = chunks, error

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for chunk in self.chunks:
            yield chunk
        if self.error:
            raise self.error


async def _send(response: Any) -> list[Any]:
    """Every ASGI message of *response*, and what it raised."""
    sent: list[Any] = []

    async def send(message: Any) -> None:
        sent.append(message)

    async def receive() -> Any:
        await asyncio.Event().wait()

    try:
        await response({"type": "http", "asgi": {"spec_version": "2.4"}}, receive, send)
    except Exception as exc:  # noqa: BLE001
        sent.append(repr(exc))
    return sent


def _outcomes(store: Path) -> list[tuple[Any, ...]]:
    gc.collect()
    return [_outcome(m) for m in _manifests(store)]


_SUCCESS = ("success", None, None)
_UNKNOWN_END = ("partial", None, "unknown")


def test_a_response_returned_again_answers_every_request(tmp_path: Path) -> None:
    responses = pytest.importorskip("starlette.responses")
    body = _Again(b"1", b"2")
    cached = responses.StreamingResponse(body)

    @capture_request("chat", data_dir=tmp_path)
    async def handle() -> Any:
        return cached

    async def serve() -> list[bytes]:
        got = []
        for _ in range(3):
            sent = await _send(await handle())
            got.append(b"".join(m["body"] for m in sent[1:]))
        return got

    assert asyncio.run(serve()) == [b"12"] * 3
    assert cached.body_iterator._inner is body  # one wrapper, not one per request
    assert _outcomes(tmp_path) == [_SUCCESS] * 3


def test_a_shared_response_whose_reads_overlap_has_no_known_outcome(tmp_path: Path) -> None:
    """Nothing tells which of the two reads belongs to which request."""
    cached = SimpleNamespace(body_iterator=_Again(b"1", b"2"))

    @capture_request("chat", data_dir=tmp_path)
    async def handle() -> Any:
        return cached

    async def serve() -> list[list[bytes]]:
        first, second = await handle(), await handle()
        return [[c async for c in first.body_iterator], [c async for c in second.body_iterator]]

    assert asyncio.run(serve()) == [[b"1", b"2"]] * 2
    assert _outcomes(tmp_path) == [_UNKNOWN_END] * 2


def test_a_first_chunk_read_ahead_does_not_change_the_outcome(tmp_path: Path) -> None:
    @capture_request("chat", data_dir=tmp_path)
    async def handle() -> Any:
        return SimpleNamespace(body_iterator=_chunks("done"))

    async def serve() -> list[bytes]:
        body = (await handle()).body_iterator
        return [await anext(body)] + [chunk async for chunk in body]

    assert asyncio.run(serve()) == [b"payload-1", b"payload-2"]
    assert _outcomes(tmp_path) == [_SUCCESS]


@pytest.mark.parametrize(
    ("thrown", "outcome"),
    [(ValueError(), _SUCCESS), (asyncio.CancelledError(), ("partial", None, "cancelled"))],
    ids=["handled-error", "cancelled-request"],
)
def test_a_generator_that_handles_what_is_thrown_in(
    tmp_path: Path, thrown: BaseException, outcome: tuple[Any, ...]
) -> None:
    @capture_request("chat", data_dir=tmp_path)
    async def handle() -> AsyncIterator[int]:
        try:
            yield 1
        except (ValueError, asyncio.CancelledError):
            yield 2

    async def serve() -> list[int]:
        stream: Any = handle()
        return [await anext(stream), await stream.athrow(thrown)] + [n async for n in stream]

    assert asyncio.run(serve()) == [1, 2]
    assert _outcomes(tmp_path) == [outcome]


class _ReadOnly:
    @property
    def body_iterator(self) -> Any:
        return _Again(b"1", b"2")


class _Ignores(_ReadOnly):
    @property
    def body_iterator(self) -> Any:
        return _Again(b"1", b"2")

    @body_iterator.setter
    def body_iterator(self, value: Any) -> None:
        pass


@pytest.mark.parametrize("response", [_ReadOnly(), _Ignores()], ids=["refuses", "ignores"])
def test_a_response_that_keeps_its_body_has_no_known_outcome(tmp_path: Path, response: Any) -> None:
    @capture_request("chat", data_dir=tmp_path)
    async def handle() -> Any:
        return response

    async def serve() -> list[bytes]:
        return [chunk async for chunk in (await handle()).body_iterator]

    assert asyncio.run(serve()) == [b"1", b"2"]
    assert _outcomes(tmp_path) == [_UNKNOWN_END]


@pytest.mark.parametrize(
    "kind", ["plain", "streamed", "reused", "reused-generator", "fails", "fails-in-iter", "raises"]
)
def test_capture_changes_no_byte_of_an_answer(tmp_path: Path, kind: str) -> None:
    responses = pytest.importorskip("starlette.responses")

    class NoIterator:
        def __aiter__(self) -> Any:
            raise LookupError("no body")

    def make() -> Any:
        if kind == "plain":
            return responses.JSONResponse({"answer": 1}, status_code=201)
        if kind == "streamed":
            return responses.StreamingResponse(iter(["a", "b"]), media_type="text/event-stream")
        if kind == "reused-generator":
            return responses.StreamingResponse(_chunks("done"))
        if kind == "fails":
            return responses.StreamingResponse(_Again(b"1", error=ValueError("late")))
        if kind == "fails-in-iter":
            return responses.StreamingResponse(NoIterator())
        return responses.StreamingResponse(_Again(b"1", b"2"), headers={"x-answer": "1"})

    async def serve(capture: bool) -> list[Any]:
        shared = make()

        async def handle() -> Any:
            if kind == "raises":
                raise ValueError("early")
            return shared if kind.startswith("reused") else make()

        served = capture_request("chat", data_dir=tmp_path)(handle) if capture else handle
        got: list[Any] = []
        for _ in range(3):
            try:
                got.append(await _send(await served()))
            except ValueError as exc:
                got.append(repr(exc))
        return got

    captured = asyncio.run(serve(capture=True))
    assert captured == asyncio.run(serve(capture=False))
    failed = {"fails": "ValueError", "fails-in-iter": "LookupError", "raises": "ValueError"}
    outcome = ("failure", failed[kind], None) if kind in failed else _SUCCESS
    assert _outcomes(tmp_path) == [outcome] * 3


def test_a_busy_lock_costs_the_outcome_and_not_the_answer(tmp_path: Path) -> None:
    @capture_request("chat", data_dir=tmp_path)
    def handle() -> Any:
        return SimpleNamespace(body_iterator=_Again(b"1", b"2"))

    async def read(response: Any) -> list[bytes]:
        return [chunk async for chunk in response.body_iterator]

    with ThreadPoolExecutor(1) as other, ray_serve._FOLLOW as held:
        assert held
        response = other.submit(handle).result(timeout=30)
    assert asyncio.run(read(response)) == [b"1", b"2"]
    assert _outcomes(tmp_path) == [_UNKNOWN_END]


def test_a_later_receipt_says_how_many_were_lost(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    assert flush(60)
    monkeypatch.setattr(ray_serve, "_lost", 0)
    monkeypatch.setattr(ray_serve, "_PENDING", queue.Queue(maxsize=2))
    monkeypatch.setattr("novafabric.capture.hooks._fail_open._warned", set())
    writing, go_on = threading.Event(), threading.Event()
    write = ray_serve._write

    def held(receipt: Any) -> None:
        writing.set()
        assert go_on.wait(60)
        write(receipt)

    # A writer of its own, on the small queue.
    monkeypatch.setattr(ray_serve, "_write", held)
    monkeypatch.setattr(ray_serve, "_worker", None)

    @capture_request("r", data_dir=tmp_path / "store")
    def handle(n: int) -> int:
        return n

    assert handle(0) == 0
    assert writing.wait(60)
    # One is being written and two wait: the next three are dropped, and still answered.
    assert [handle(n) for n in range(1, 6)] == [1, 2, 3, 4, 5]
    go_on.set()
    kept = _manifests(tmp_path / "store")
    assert len(kept) == 3
    assert {_facet(m)["receipts_lost"] for m in kept} == {3}
    (warning,) = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert "receipts_lost" in warning and "this log only" not in warning


def test_a_receipt_that_could_not_be_written_is_counted_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert flush(60)
    monkeypatch.setattr(ray_serve, "_lost", 0)
    blocked = tmp_path / "blocked"
    blocked.write_text("not a directory")

    @capture_request("lost", data_dir=blocked)
    def lost() -> int:
        return 1

    @capture_request("kept", data_dir=tmp_path / "store")
    def kept() -> int:
        return 2

    assert (lost(), kept()) == (1, 2)
    (manifest,) = _manifests(tmp_path / "store")
    assert _facet(manifest)["receipts_lost"] == 1


_DIGEST = "sha256:" + "0a" * 32


def test_the_model_identity_a_deployment_declares_is_recorded_as_declared(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_serve(monkeypatch)

    @capture_request(
        "chat", data_dir=tmp_path, model_revision="org/model@9f3c1e2", image_digest=_DIGEST
    )
    def handle() -> int:
        return 1

    assert handle() == 1
    (manifest,) = _manifests(tmp_path)
    facet = _facet(manifest)
    assert facet["configured_model_revision"] == "org/model@9f3c1e2"
    assert facet["declared_image_digest"] == _DIGEST
    # Declared by the deployment; nothing says that these weights were loaded.
    assert not any("artifact" in key or "verified" in key for key in facet)


@pytest.mark.parametrize(
    ("revision", "digest"),
    [
        ("two words", "latest"),
        ("x" * 257, "sha256:" + "0a" * 31),
        ("line\nbreak", "registry.example/model:v1"),
        ("", _DIGEST.upper()),
        ("https://user:s3cr3t@host/repo", None),
        ("user:s3cr3t@host/repo", "latest"),
    ],
)
def test_a_declared_value_of_the_wrong_shape_is_unknown(
    tmp_path: Path, revision: str, digest: str | None
) -> None:
    @capture_request("chat", data_dir=tmp_path, model_revision=revision, image_digest=digest)
    def handle() -> int:
        return 1

    assert handle() == 1
    (manifest,) = _manifests(tmp_path)
    facet = _facet(manifest)
    assert facet["configured_model_revision"] == "unknown"
    assert facet["declared_image_digest"] == "unknown"


@pytest.mark.parametrize(
    ("role", "recorded"),
    [("ingress", "ingress"), ("model", "model"), ("router", "unknown"), ("Model", "unknown")],
)
def test_the_role_a_deployment_declares_is_one_of_two_or_unknown(
    tmp_path: Path, role: Any, recorded: str
) -> None:
    @capture_request("chat", data_dir=tmp_path, role=role)
    def handle() -> int:
        return 1

    assert handle() == 1
    (manifest,) = _manifests(tmp_path)
    assert _facet(manifest)["declared_role"] == recorded


# ── a digest of the model files ──────────────────────────────────────────


def _model(tmp_path: Path) -> Path:
    folder = tmp_path / "models" / "secret-model-name"
    folder.mkdir(parents=True)
    (folder / "weights.bin").write_bytes(b"weights-canary")
    return folder


def test_the_named_model_files_are_hashed_once_off_the_request_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_serve(monkeypatch)
    folder = _model(tmp_path)
    real, threads = ray_serve.hash_tree, []

    def counted(*args: Any) -> Any:
        threads.append(threading.current_thread().name)
        return real(*args)

    monkeypatch.setattr(ray_serve, "hash_tree", counted)

    @capture_request("chat", data_dir=tmp_path / "store", model_files=folder)
    def answer() -> None:
        return None

    answer()
    answer()

    first, second = (_facet(m) for m in _manifests(tmp_path / "store"))
    expected, _, _ = real(folder, 1 << 30, 1000)
    assert first["model_files_digest"] == second["model_files_digest"] == expected
    assert first["model_files_digest_source"] == "verified"
    assert threads == ["novafabric-ray-serve"]
    held = b"".join(p.read_bytes() for p in (tmp_path / "store").rglob("*") if p.is_file())
    assert b"weights-canary" not in held and b"secret-model-name" not in held


@pytest.mark.parametrize(
    ("kind", "reason"),
    [("missing", "unreadable"), ("link", "link"), ("large", "too_large"), ("number", "not_a_path")],
)
def test_model_files_that_cannot_be_read_are_not_verified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str, reason: str
) -> None:
    _fake_serve(monkeypatch)
    folder = _model(tmp_path)
    if kind == "link":
        (folder / "other").symlink_to(folder / "weights.bin")
    target: Any = {"missing": tmp_path / "none", "number": 7}.get(kind, folder)

    @capture_request(
        "chat", data_dir=tmp_path / "store", model_files=target,
        model_files_max_bytes=3 if kind == "large" else 1 << 30,
    )
    def answer() -> str:
        return "ok"

    assert answer() == "ok"

    (facet,) = (_facet(m) for m in _manifests(tmp_path / "store"))
    assert facet["model_files_digest"] == "unknown"
    assert facet["model_files_not_verified_reason"] == reason
    assert "model_files_digest_source" not in facet


@pytest.mark.parametrize(
    ("failure", "failures", "reads", "verified"),
    [
        (OSError("busy"), 1, 2, 4),
        (NotVerifiable("changed_while_reading"), 2, 3, 3),
        (OSError("gone"), 99, 3, 0),  # given up: a large tree is not read for every request
        (NotVerifiable("too_large"), 99, 1, 0),
    ],
    ids=["unreadable-once", "changed-twice", "unreadable-always", "too-large"],
)
def test_a_model_read_that_may_succeed_later_is_tried_again_a_few_times(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    failure: Exception, failures: int, reads: int, verified: int,
) -> None:
    _fake_serve(monkeypatch)
    folder = _model(tmp_path)
    real, calls = ray_serve.hash_tree, []

    def flaky(*args: Any) -> Any:
        calls.append(1)
        if len(calls) <= failures:
            raise failure
        return real(*args)

    monkeypatch.setattr(ray_serve, "hash_tree", flaky)
    monkeypatch.setattr(ray_serve, "_MODEL_RETRY_S", 0.0)

    @capture_request("chat", data_dir=tmp_path / "store", model_files=folder)
    def answer() -> None:
        return None

    for _ in range(5):
        answer()

    facets = [_facet(m) for m in _manifests(tmp_path / "store")]
    assert len(calls) == reads
    assert [f.get("model_files_digest_source") for f in facets].count("verified") == verified


def test_a_failed_model_read_is_not_tried_again_at_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A mount that is gone for a moment must not use up every read within milliseconds.
    _fake_serve(monkeypatch)
    folder = _model(tmp_path)
    real, calls = ray_serve.hash_tree, []

    def once_busy(*args: Any) -> Any:
        calls.append(1)
        if len(calls) == 1:
            raise OSError("busy")
        return real(*args)

    monkeypatch.setattr(ray_serve, "hash_tree", once_busy)
    monkeypatch.setattr(ray_serve, "_MODEL_RETRY_S", 3600.0)

    @capture_request("chat", data_dir=tmp_path / "store", model_files=folder)
    def answer() -> None:
        return None

    for _ in range(3):
        answer()
    first = [_facet(m) for m in _manifests(tmp_path / "store")]
    assert len(calls) == 1
    assert {f["model_files_not_verified_reason"] for f in first} == {"unreadable"}

    # The wait is over.
    ((key, (failed, _, found)),) = [
        item for item in ray_serve._model_failures.items() if item[0][0] == str(folder)
    ]
    ray_serve._model_failures[key] = (failed, 0.0, found)
    answer()
    later = [_facet(m) for m in _manifests(tmp_path / "store")]
    assert len(calls) == 2
    assert [f.get("model_files_digest_source") for f in later].count("verified") == 1


def test_without_model_files_a_receipt_has_no_such_field(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_serve(monkeypatch)

    @capture_request("chat", data_dir=tmp_path)
    def answer() -> None:
        return None

    answer()

    (facet,) = (_facet(m) for m in _manifests(tmp_path))
    assert not [key for key in facet if key.startswith("model_files")]
