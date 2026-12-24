"""``novafabric.adapters.ray_serve`` (experimental), against stand-ins for Ray Serve."""
from __future__ import annotations

import asyncio
import contextvars
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import jsonschema
import pytest
import yaml

from novafabric.adapters import ray_serve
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
        "outcome_scope": "handler_return",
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


def test_generator_handlers_are_refused() -> None:
    def stream() -> Any:
        yield 1

    with pytest.raises(TypeError):
        capture_request()(stream)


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
