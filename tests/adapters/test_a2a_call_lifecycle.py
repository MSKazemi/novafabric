"""The A2A capsule spans the whole call, as the real ``BaseClient`` drives it.

``BaseClient`` calls an interceptor's ``after`` once for *every* streamed event,
and not at all when the transport raises. Both are driven here through the real
client with a scripted transport.
"""
from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
import yaml

pytest.importorskip("a2a.client.base_client")

from a2a.client import ClientConfig  # noqa: E402
from a2a.client.base_client import BaseClient  # noqa: E402
from a2a.types.a2a_pb2 import (  # noqa: E402
    AgentCapabilities,
    AgentCard,
    CancelTaskRequest,
    Message,
    Part,
    SendMessageRequest,
    SendMessageResponse,
    StreamResponse,
    Task,
    TaskState,
    TaskStatus,
    TaskStatusUpdateEvent,
)

from novafabric.adapters.a2a import NovaA2AInterceptor  # noqa: E402
from novafabric.capture._content_policy import resolve_run_content_policy  # noqa: E402
from novafabric.capture.capsule import CapsuleWriter  # noqa: E402
from novafabric.replay._errors import ReplayUnsupportedSurfaceError  # noqa: E402
from novafabric.replay._replayability import not_reexecutable_reason  # noqa: E402


def _status(state: int) -> StreamResponse:
    return StreamResponse(
        status_update=TaskStatusUpdateEvent(task_id="t1", status=TaskStatus(state=state))
    )


class _Transport:
    def __init__(self, events: list[Any]) -> None:
        self.events = events

    async def send_message(self, request: Any, *, context: Any = None) -> Any:
        event = self.events[0]
        if isinstance(event, BaseException):
            raise event
        return event

    async def send_message_streaming(self, request: Any, *, context: Any = None) -> Any:
        for event in self.events:
            if isinstance(event, BaseException):
                raise event
            yield event


def _client(tmp_path: Path, events: list[Any], *, streaming: bool) -> BaseClient:
    card = AgentCard(name="remote", capabilities=AgentCapabilities(streaming=streaming))
    return BaseClient(
        card,
        ClientConfig(streaming=streaming),
        _Transport(events),  # type: ignore[arg-type]
        [NovaA2AInterceptor(tmp_path)],  # type: ignore[list-item]
    )


@pytest.fixture(autouse=True)
def released() -> Iterator[list[str]]:
    """Count hook releases without patching live SDKs."""
    tokens: list[str] = []
    with (
        patch("novafabric.adapters.a2a.capture_environment", return_value={}),
        patch("novafabric.capture.hooks.install_all", return_value="own:test"),
        patch("novafabric.capture.hooks.uninstall_all", side_effect=tokens.append),
    ):
        yield tokens


def _manifests(tmp_path: Path) -> list[dict]:
    return [yaml.safe_load(p.read_text()) for p in sorted(tmp_path.glob("*/capsule.yaml"))]


def _responses(tmp_path: Path) -> list[dict]:
    (log,) = tmp_path.glob("*/a2a-tasks.jsonl")
    entries = [json.loads(line) for line in log.read_text().splitlines()]
    return [e for e in entries if e["direction"] == "response"]


async def _drain(client: BaseClient) -> None:
    async for _ in client.send_message(SendMessageRequest()):
        pass


def test_stream_capsule_holds_every_event_and_closes_at_the_final_one(
    tmp_path: Path, released: list[str]
) -> None:
    events = [
        _status(TaskState.TASK_STATE_WORKING),
        _status(TaskState.TASK_STATE_WORKING),
        _status(TaskState.TASK_STATE_COMPLETED),
    ]
    open_after_first: list[int] = []

    async def _main() -> None:
        async for _ in _client(tmp_path, events, streaming=True).send_message(
            SendMessageRequest()
        ):
            open_after_first.append(len(released))

    asyncio.run(_main())

    assert open_after_first[0] == 0, "hooks released while the stream was still running"
    (manifest,) = _manifests(tmp_path)
    assert manifest["status"] == "success"
    assert len(_responses(tmp_path)) == 3
    assert len(released) == 1


@pytest.mark.parametrize("streaming", [True, False])
def test_transport_error_is_a_failure_recorded_before_the_task_ends(
    tmp_path: Path, released: list[str], streaming: bool
) -> None:
    error = ConnectionError("peer gone")
    events: list[Any] = [error]
    if streaming:
        events.insert(0, _status(TaskState.TASK_STATE_WORKING))

    async def _main() -> None:
        with pytest.raises(ConnectionError) as raised:
            await _drain(_client(tmp_path, events, streaming=streaming))
        assert raised.value is error
        # The task is still running: the capsule is already written.
        (manifest,) = _manifests(tmp_path)
        assert (manifest["status"], manifest["exit_code"]) == ("failure", 1)
        assert manifest["error"]["type"] == "ConnectionError"
        assert "peer gone" not in manifest["error"]["message"]
        assert "partial_reason" not in manifest["metadata"]
        assert len(released) == 1

    asyncio.run(_main())
    assert len(released) == 1


@pytest.mark.parametrize("streaming", [True, False])
def test_a_retry_in_the_same_task_is_its_own_run(
    tmp_path: Path, released: list[str], streaming: bool
) -> None:
    done = (
        _status(TaskState.TASK_STATE_COMPLETED)
        if streaming
        else SendMessageResponse(
            task=Task(id="t1", status=TaskStatus(state=TaskState.TASK_STATE_COMPLETED))
        )
    )
    events: list[Any] = [ConnectionError("peer gone")]
    client = _client(tmp_path, events, streaming=streaming)

    async def _main() -> None:
        with pytest.raises(ConnectionError):
            await _drain(client)
        events[0] = done
        await _drain(client)

    asyncio.run(_main())

    assert sorted(m["status"] for m in _manifests(tmp_path)) == ["failure", "success"]
    assert len(released) == 2


def test_at_a_payload_level_the_error_message_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _level(monkeypatch, "forensic")

    async def _main() -> None:
        with pytest.raises(ConnectionError):
            await _drain(_client(tmp_path, [ConnectionError("peer gone")], streaming=False))

    asyncio.run(_main())

    (manifest,) = _manifests(tmp_path)
    assert manifest["error"]["message"] == "peer gone"


def test_a_very_long_error_message_is_cut_and_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _level(monkeypatch, "forensic")
    text = "peer gone " * 2_000

    async def _main() -> None:
        with pytest.raises(ConnectionError):
            await _drain(_client(tmp_path, [ConnectionError(text)], streaming=False))

    asyncio.run(_main())

    (manifest,) = _manifests(tmp_path)
    assert manifest["error"]["message"] == text[:8_000] + " [cut from 20000 characters]"


def test_a_cancelled_call_is_partial_at_once(tmp_path: Path) -> None:
    async def _main() -> None:
        with pytest.raises(asyncio.CancelledError):
            await _drain(_client(tmp_path, [asyncio.CancelledError()], streaming=False))
        (manifest,) = _manifests(tmp_path)
        assert manifest["status"] == "partial"
        assert manifest["metadata"]["partial_reason"] == "cancelled"

    asyncio.run(_main())


def test_another_calls_error_leaves_an_open_stream_alone(tmp_path: Path) -> None:
    events = [
        _status(TaskState.TASK_STATE_WORKING),
        _status(TaskState.TASK_STATE_COMPLETED),
    ]
    other = _client(tmp_path / "other", [ConnectionError("peer gone")], streaming=False)

    async def _main() -> None:
        stream = _client(tmp_path / "open", events, streaming=True).send_message(
            SendMessageRequest()
        )
        await anext(stream)  # type: ignore[arg-type]
        with pytest.raises(ConnectionError):
            await _drain(other)
        assert _manifests(tmp_path / "open") == []
        async for _ in stream:
            pass

    asyncio.run(_main())

    assert [m["status"] for m in _manifests(tmp_path / "open")] == ["success"]
    assert [m["status"] for m in _manifests(tmp_path / "other")] == ["failure"]


@pytest.mark.parametrize("streaming", [True, False])
def test_a_failed_task_is_a_failed_run(tmp_path: Path, streaming: bool) -> None:
    if streaming:
        events: list[Any] = [_status(TaskState.TASK_STATE_FAILED)]
    else:
        task = Task(id="t1", status=TaskStatus(state=TaskState.TASK_STATE_FAILED))
        events = [SendMessageResponse(task=task)]

    asyncio.run(_drain(_client(tmp_path, events, streaming=streaming)))

    (manifest,) = _manifests(tmp_path)
    assert manifest["status"] == "failure"
    assert manifest["exit_code"] == 1


@pytest.mark.parametrize("streaming", [True, False])
@pytest.mark.parametrize(
    ("state", "reason"),
    [
        (TaskState.TASK_STATE_SUBMITTED, "no_final_response"),
        (TaskState.TASK_STATE_WORKING, "no_final_response"),
        (TaskState.TASK_STATE_UNSPECIFIED, "no_final_response"),
        (TaskState.TASK_STATE_INPUT_REQUIRED, "interrupted"),
        (TaskState.TASK_STATE_AUTH_REQUIRED, "interrupted"),
    ],
)
def test_an_unfinished_task_is_a_partial_run(
    tmp_path: Path, released: list[str], streaming: bool, state: int, reason: str
) -> None:
    if streaming:
        events: list[Any] = [_status(state)]
    else:
        task = Task(id="t1", status=TaskStatus(state=state))
        events = [SendMessageResponse(task=task)]

    asyncio.run(_drain(_client(tmp_path, events, streaming=streaming)))

    (manifest,) = _manifests(tmp_path)
    assert manifest["status"] == "partial"
    assert manifest["metadata"]["partial_reason"] == reason
    assert manifest["exit_code"] == 0
    assert "error" not in manifest
    assert len(released) == 1


@pytest.mark.parametrize("streaming", [True, False])
def test_a_direct_message_reply_is_a_success(tmp_path: Path, streaming: bool) -> None:
    reply = Message(message_id="m2", parts=[Part(text="done")])
    events: list[Any] = [
        StreamResponse(message=reply) if streaming else SendMessageResponse(message=reply)
    ]

    asyncio.run(_drain(_client(tmp_path, events, streaming=streaming)))

    (manifest,) = _manifests(tmp_path)
    assert manifest["status"] == "success"


def test_a_stream_advanced_one_task_per_event_stays_open(tmp_path: Path) -> None:
    """Keep-alive servers run each ``anext`` in its own task."""
    events = [
        _status(TaskState.TASK_STATE_WORKING),
        _status(TaskState.TASK_STATE_COMPLETED),
    ]

    async def _main() -> None:
        stream = _client(tmp_path, events, streaming=True).send_message(SendMessageRequest())
        for _ in events:
            await asyncio.create_task(anext(stream))  # type: ignore[arg-type]

    asyncio.run(_main())

    (manifest,) = _manifests(tmp_path)
    assert manifest["status"] == "success"
    assert len(_responses(tmp_path)) == 2


# ── what the task stream keeps at each capture level ──────────────────────────

# Not all hex digits: the streams are searched for it, and they hold random span ids.
_CANARY = "ZQ-4471"
_TEXT = f"the user asked about order {_CANARY}"
_REPLY = f"order {_CANARY} ships to Via Roma 1"


def _exchange(tmp_path: Path, request_text: str, reply_text: str) -> list[dict]:
    """One non-streaming call that ends completed; the task-stream entries."""
    reply = SendMessageResponse(
        task=Task(
            id="t1",
            status=TaskStatus(
                state=TaskState.TASK_STATE_COMPLETED,
                message=Message(message_id="m2", parts=[Part(text=reply_text)]),
            ),
        )
    )

    async def _main() -> None:
        async for _ in _client(tmp_path, [reply], streaming=False).send_message(
            SendMessageRequest(message=Message(message_id="m1", parts=[Part(text=request_text)]))
        ):
            pass

    asyncio.run(_main())
    (log,) = tmp_path.glob("*/a2a-tasks.jsonl")
    return [json.loads(line) for line in log.read_text().splitlines()]


def _level(monkeypatch: pytest.MonkeyPatch, level: str | None) -> None:
    if level is None:
        monkeypatch.delenv("NOVA_CAPTURE_LEVEL", raising=False)
    else:
        monkeypatch.setenv("NOVA_CAPTURE_LEVEL", level)


@pytest.mark.parametrize("level", [None, "minimal", "standard"])
def test_below_forensic_the_task_stream_holds_digests_not_payloads(
    level: str | None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _level(monkeypatch, level)
    request, response = _exchange(tmp_path, _TEXT, _REPLY)

    assert "input" not in request and "result" not in response
    assert request["input_digest"].startswith("sha256:")
    assert response["result_digest"].startswith("sha256:")
    # A digest says nothing about how the task ended, so the state is kept.
    assert response["state"] == "TASK_STATE_COMPLETED"
    for path in tmp_path.rglob("*"):
        if path.is_file():
            content = path.read_bytes()
            assert _CANARY.encode() not in content, path.name


def test_the_task_stream_digests_follow_the_content(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _level(monkeypatch, None)
    first = _exchange(tmp_path / "a", _TEXT, _REPLY)
    same = _exchange(tmp_path / "b", _TEXT, _REPLY)
    other = _exchange(tmp_path / "c", _TEXT + "?", _REPLY + "?")

    assert first[0]["input_digest"] == same[0]["input_digest"] != other[0]["input_digest"]
    assert first[1]["result_digest"] == same[1]["result_digest"] != other[1]["result_digest"]


def test_an_oversized_payload_keeps_neither_content_nor_digest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _level(monkeypatch, None)
    request, response = _exchange(tmp_path, "x " * 40_000, _REPLY)

    assert set(request) == {"direction", "method", "agent"}
    assert response["result_digest"].startswith("sha256:")


@pytest.mark.parametrize("level", ["forensic", "air_gapped"])
def test_at_a_payload_level_the_task_stream_holds_the_payloads(
    level: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _level(monkeypatch, level)
    request, response = _exchange(tmp_path, _TEXT, _REPLY)

    assert request["input"]["message"]["parts"][0]["text"] == _TEXT
    assert response["result"]["task"]["status"]["message"]["parts"][0]["text"] == _REPLY
    assert "input_digest" not in request and "result_digest" not in response


@pytest.mark.parametrize("level", [None, "standard"])
def test_under_a_content_policy_the_task_stream_holds_no_unkeyed_digest(
    level: str | None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _level(monkeypatch, level)
    policy = resolve_run_content_policy(preview=True, key_dir=tmp_path.parent / "keys")
    monkeypatch.setattr(CapsuleWriter, "content_policy", property(lambda _self: policy))

    request, response = _exchange(tmp_path, _TEXT, _REPLY)

    assert not {"input", "input_digest"} & set(request)
    assert not {"result", "result_digest"} & set(response)
    assert response["state"] == "TASK_STATE_COMPLETED"


@pytest.mark.parametrize("policy", ["fail", "warn"])
@pytest.mark.parametrize("operation", ["send_message", "cancel_task"])
def test_under_replay_the_remote_agent_is_not_called(
    operation: str, policy: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = tmp_path.parent / f"{tmp_path.name}-events.jsonl"
    monkeypatch.setenv("NOVAFABRIC_REPLAY_MODE", "mocked")
    monkeypatch.setenv("NOVAFABRIC_REPLAY_EVENTS_PATH", str(log))
    monkeypatch.setenv("NOVAFABRIC_REPLAY_DIVERGENCE_POLICY", policy)
    transport = MagicMock()
    card = AgentCard(name="remote", capabilities=AgentCapabilities(streaming=False))
    client = BaseClient(
        card, ClientConfig(streaming=False), transport,
        [NovaA2AInterceptor(tmp_path)],  # type: ignore[list-item]
    )

    async def call() -> None:
        if operation == "send_message":
            async for _ in client.send_message(SendMessageRequest()):
                pass
        else:
            await client.cancel_task(CancelTaskRequest(id="t1"))

    with pytest.raises(ReplayUnsupportedSurfaceError):
        asyncio.run(call())

    assert transport.method_calls == []
    refused = [
        event for event in map(json.loads, log.read_text().splitlines())
        if event.get("kind") == "unsupported_surface"
    ]
    assert [(e["policy"], e["surface"]) for e in refused] == [("fail", f"A2A {operation}")]
    assert not list(tmp_path.rglob("capsule.yaml"))


def test_an_a2a_capsule_cannot_be_rerun_by_mocked_replay(tmp_path: Path) -> None:
    _exchange(tmp_path, _TEXT, _REPLY)
    (manifest,) = _manifests(tmp_path)

    assert "deployed agent (adapter a2a)" in str(not_reexecutable_reason(manifest))
