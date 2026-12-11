"""Preflight says a call is not servable when replay would refuse the SDK method.

``anthropic``'s ``beta.messages.create`` is recorded on the generic wire, response
included, so the capture-time summary and ``--dry-run`` said strict mocked replay
would serve it. The dispatcher refuses that method before any request is sent. The
wire record now names the method, and the summary reports it with that reason. The
same holds for a ``with_raw_response`` call that raised, which sat in the
``messages.create`` queue.
"""

from __future__ import annotations

import asyncio
import json
import sys
import types
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from novafabric.capture.capsule import CapsuleWriter
from novafabric.capture.hooks._anthropic import AnthropicHook
from novafabric.capture.hooks._httpx import HttpxHook
from novafabric.replay._contract import model_queues
from novafabric.replay._dispatcher import UNSUPPORTED_MODEL_SURFACES
from novafabric.replay._engine import ReplayEngine
from novafabric.replay._errors import ModelSurfaceNotServableError
from novafabric.replay._flags import ReplayFlags
from novafabric.replay._replayability_summary import assess
from novafabric.replay._servability import NOT_SERVABLE, SERVABLE, TRANSPORT, classify

httpx = pytest.importorskip("httpx")

URL = "https://api.anthropic.com/v1/messages?beta=true"
EXT = "io.novafabric.unserved_sdk_surface"
BODY = {
    "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-x",
    "content": [{"type": "text", "text": "hi"}], "stop_reason": "end_turn",
    "usage": {"input_tokens": 3, "output_tokens": 7},
}
BETA = "anthropic.beta.messages"
SCHEMA = json.loads(
    (Path(__file__).parents[2] / "src/novafabric/schemas/model-call.schema.json").read_text())


def _client() -> Any:
    return httpx.Client(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json=BODY)))


def _post() -> Any:
    with _client() as client:
        return client.post(URL, json={"model": "claude-x", "messages": []})


class _Manager:
    def __enter__(self) -> Any:
        return _post()

    def __exit__(self, *exc: Any) -> None:
        return None


class _AsyncManager:
    async def __aenter__(self) -> Any:
        return await asyncio.to_thread(_post)

    async def __aexit__(self, *exc: Any) -> None:
        return None


class Messages:
    def create(self, **kwargs: Any) -> Any:
        return _post()

    def stream(self, **kwargs: Any) -> Any:
        return _Manager()


class AsyncMessages:
    async def create(self, **kwargs: Any) -> Any:
        return await asyncio.to_thread(_post)

    def stream(self, **kwargs: Any) -> Any:
        return _AsyncManager()


@pytest.fixture(autouse=True)
def fake_sdk(monkeypatch: pytest.MonkeyPatch) -> None:
    names = (
        "anthropic", "anthropic.resources", "anthropic.resources.messages",
        "anthropic.resources.beta", "anthropic.resources.beta.messages",
    )
    modules = {name: types.ModuleType(name) for name in names}
    for name, module in modules.items():
        monkeypatch.setitem(sys.modules, name, module)
        parent, _, child = name.rpartition(".")
        if parent:
            setattr(modules[parent], child, module)
    beta = modules["anthropic.resources.beta.messages"]
    beta.Messages = Messages  # type: ignore[attr-defined]
    beta.AsyncMessages = AsyncMessages  # type: ignore[attr-defined]


@pytest.fixture
def writer(tmp_path: Path) -> CapsuleWriter:
    w = CapsuleWriter(run_id="01HXAY7M5JZ8R7K4P9DPBYK2WX", base_dir=tmp_path)
    w.open()
    return w


@pytest.fixture
def hooks(writer: CapsuleWriter) -> Iterator[None]:
    anthropic_hook = AnthropicHook(writer=writer, parent_span_id="0" * 16)
    wire_hook = HttpxHook(writer=writer, parent_span_id="0" * 16)
    wire_hook.install()
    anthropic_hook.install()
    try:
        yield
    finally:
        anthropic_hook.uninstall()
        wire_hook.uninstall()


def _records(writer: CapsuleWriter) -> list[dict[str, Any]]:
    text = (writer.capsule_dir / "model-calls.jsonl").read_text()
    records = [json.loads(line) for line in text.splitlines()]
    for record in records:
        jsonschema.validate(record, SCHEMA)
    return records


def _sync_create() -> None:
    Messages().create()


def _async_create() -> None:
    asyncio.run(AsyncMessages().create())


def _sync_stream() -> None:
    with Messages().stream():
        pass


def _async_stream() -> None:
    async def go() -> None:
        async with AsyncMessages().stream():
            pass

    asyncio.run(go())


CALLS = [
    (_sync_create, f"{BETA}.create"),
    (_async_create, f"{BETA}.create (async)"),
    (_sync_stream, f"{BETA}.stream"),
    (_async_stream, f"{BETA}.stream (async)"),
]


def test_every_beta_method_replay_refuses_is_named() -> None:
    refused = {s for *_, s in UNSUPPORTED_MODEL_SURFACES if s.startswith(BETA)}
    assert refused == {surface for _, surface in CALLS}


@pytest.mark.parametrize(("call", "surface"), CALLS, ids=[s for _, s in CALLS])
def test_a_refused_method_is_not_servable(
    writer: CapsuleWriter, hooks: None, call: Any, surface: str,
) -> None:
    call()
    records = _records(writer)
    (record,) = records
    assert record["extensions"][EXT] == surface
    assert classify(records) == [NOT_SERVABLE]
    assert not any(model_queues(records).values())


def test_a_plain_request_to_the_same_url_stays_servable(
    writer: CapsuleWriter, hooks: None,
) -> None:
    _post()
    records = _records(writer)
    assert EXT not in records[0]["extensions"]
    assert classify(records) == [SERVABLE]


def test_uninstall_restores_the_beta_methods(writer: CapsuleWriter) -> None:
    originals = (Messages.create, Messages.stream, AsyncMessages.create, AsyncMessages.stream)
    hook = AnthropicHook(writer=writer, parent_span_id="0" * 16)
    hook.install()
    assert Messages.create is not originals[0]
    hook.uninstall()
    assert (Messages.create, Messages.stream, AsyncMessages.create,
            AsyncMessages.stream) == originals


def _raise(**kwargs: Any) -> Any:
    raise RuntimeError("429")


def test_a_raw_response_call_that_raised_is_not_servable(writer: CapsuleWriter) -> None:
    hook = AnthropicHook(writer=writer, parent_span_id="0" * 16)
    with pytest.raises(RuntimeError):
        hook._intercept(
            _raise, model="m", messages=[],
            extra_headers={"X-Stainless-Raw-Response": "raw"})
    records = _records(writer)
    assert classify(records) == [NOT_SERVABLE]
    assert not any(model_queues(records).values())


def _manifest() -> dict[str, Any]:
    return {
        "run_id": "01KTESTAAAAAAAAAAAAAAAAAAA", "status": "success",
        "command": ["python", "agent.py"], "capture_mode": "cli-wrapper", "exit_code": 0,
    }


def test_the_summary_and_the_refusal_give_the_reason(
    writer: CapsuleWriter, hooks: None,
) -> None:
    _sync_create()
    summary = assess(_manifest(), _records(writer), [])
    doc = summary.as_dict()
    assert doc["strict_mocked"] == "refuse"
    reason = f"{BETA}.create, which mocked replay does not serve"
    assert reason in summary.one_line()
    assert reason in doc["refusal"]["message"]
    assert "no recorded response" not in doc["refusal"]["message"]
    # The persisted shape is unchanged (count and hosts only).
    assert doc["refusal"]["model_calls_not_servable_by_system"] == {
        "anthropic": {"count": 1, "hosts": ["api.anthropic.com"]}}


def test_dry_run_gives_the_reason(
    writer: CapsuleWriter, hooks: None, tmp_path: Path,
) -> None:
    _sync_create()
    (writer.capsule_dir / "capsule.yaml").write_text(json.dumps(_manifest()))
    engine = ReplayEngine(
        writer.capsule_dir, ReplayFlags(mode="mocked", dry_run=True),
        base_dir=tmp_path / "replays")
    result = engine.run()
    assert result.error is not None and result.error["type"] == "ModelSurfaceNotServable"
    assert f"{BETA}.create, which mocked replay does not serve" in result.error["message"]
    (report,) = (tmp_path / "replays").rglob("dry_run_report.txt")
    assert f"-- {BETA}.create is not served by mocked replay" in report.read_text()


def test_a_call_with_no_response_and_a_refused_call_give_both_reasons() -> None:
    message = str(ModelSurfaceNotServableError(
        {"anthropic": {"count": 2, "hosts": []}}, {f"{BETA}.create": 1}))
    assert "no recorded response on a surface replay serves" in message
    assert f"{BETA}.create, which mocked replay does not serve" in message


def test_a_capsule_cannot_put_its_own_text_in_the_reason() -> None:
    record = {
        "model_call_id": "x", "gen_ai.system": "anthropic", "status": "success",
        "gen_ai.response.choices": [],
        "extensions": {EXT: "[bold]nonsense\n" * 20},
    }
    message = assess(_manifest(), [record], []).as_dict()["refusal"]["message"]
    assert "nonsense" not in message and "an SDK method" in message


def test_transport_records_are_unchanged() -> None:
    record = {"model_call_id": "t", "gen_ai.system": "anthropic",
              "extensions": {"io.novafabric.record_role": "transport", EXT: f"{BETA}.create"}}
    assert classify([record]) == [TRANSPORT]
