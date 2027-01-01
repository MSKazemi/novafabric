"""The Bedrock AgentCore adapter (review eval-adapters-query-12).

(a) ``bedrock-traces.jsonl`` was never written: the adapter looked for
``orchestrationTrace`` in ``event["trace"]``, but botocore's ``ResponseStream.trace``
is a ``TracePart`` whose trace kinds live one level down, at
``event["trace"]["trace"]`` (``bedrock-agent-runtime`` service model, shapes
``TracePart`` / ``Trace``) — while the manifest pointed at the file.
(b) The caller's whole ``inputText`` was copied into ``capsule.yaml`` at every
capture level.
(c) A caller that stopped reading the completion stream, or a stream that raised
mid-way (throttling), left no capsule at all and the wire hooks installed for the
rest of the process; every capsule that was written said ``status: success``.
"""
from __future__ import annotations

import datetime as dt
import gc
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
import yaml

from novafabric.adapters import bedrock_agentcore
from novafabric.adapters.bedrock_agentcore import _WrappedBedrockClient
from novafabric.replay._errors import ReplayUnsupportedSurfaceError
from novafabric.replay._replayability import not_reexecutable_reason

_PROMPT = "my secret plan for Q4"


def _trace_event(kind: str, body: dict[str, Any]) -> dict[str, Any]:
    """One ``ResponseStream`` event carrying a ``TracePart``, as botocore yields it."""
    return {
        "trace": {
            "agentId": "AGENT1",
            "agentAliasId": "ALIAS1",
            "sessionId": "sess-1",
            "eventTime": dt.datetime(2026, 10, 24, tzinfo=dt.timezone.utc),
            "trace": {kind: body},
        }
    }


_ORCH = {"modelInvocationInput": {"text": f"Human: {_PROMPT}", "type": "ORCHESTRATION"}}


def _events() -> list[dict[str, Any]]:
    return [
        _trace_event("orchestrationTrace", _ORCH),
        _trace_event("guardrailTrace", {"action": "NONE"}),
        {"chunk": {"bytes": b"Hello"}},
    ]


@pytest.fixture(autouse=True)
def _no_real_hooks() -> Iterator[None]:
    with (
        patch("novafabric.adapters._capsule.capture_environment", return_value={}),
        patch("novafabric.capture.hooks.install_all"),
        patch("novafabric.capture.hooks.uninstall_all"),
    ):
        yield


def _invoke(tmp_path: Path, stream: Any) -> dict[str, Any]:
    inner = MagicMock()
    inner.invoke_agent.return_value = {"completion": stream, "sessionId": "sess-1"}
    client = _WrappedBedrockClient(inner, tmp_path)
    return client.invoke_agent(
        agentId="AGENT1", agentAliasId="ALIAS1", sessionId="sess-1", inputText=_PROMPT
    )


def _capsule(tmp_path: Path) -> tuple[Path, dict[str, Any]]:
    (manifest_path,) = tmp_path.rglob("capsule.yaml")
    return manifest_path.parent, yaml.safe_load(manifest_path.read_text())


def _traces(cap_dir: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in (cap_dir / "bedrock-traces.jsonl").read_text().splitlines()]


# ── (a) the trace stream is written from the shape botocore yields ────────────


def test_trace_parts_are_written_and_the_manifest_points_at_them(tmp_path: Path) -> None:
    response = _invoke(tmp_path, iter(_events()))
    assert len(list(response["completion"])) == 3  # the caller sees every event
    cap_dir, manifest = _capsule(tmp_path)
    records = _traces(cap_dir)
    assert [r["trace_type"] for r in records] == ["orchestrationTrace", "guardrailTrace"]
    assert records[0]["agent_id"] == "AGENT1"
    assert manifest["extensions"]["com.amazonaws.bedrock"]["traces_ref"] == "bedrock-traces.jsonl"
    assert manifest["status"] == "success"


def test_no_trace_events_means_no_traces_ref(tmp_path: Path) -> None:
    """enableTrace is off by default: then there is no file and no pointer to one."""
    list(_invoke(tmp_path, iter([{"chunk": {"bytes": b"Hi"}}]))["completion"])
    cap_dir, manifest = _capsule(tmp_path)
    assert not (cap_dir / "bedrock-traces.jsonl").exists()
    assert "com.amazonaws.bedrock" not in (manifest.get("extensions") or {})


# ── (b) the prompt is not copied into the manifest; traces follow the level ──


def test_the_prompt_is_not_in_the_manifest(tmp_path: Path) -> None:
    list(_invoke(tmp_path, iter(_events()))["completion"])
    cap_dir, manifest = _capsule(tmp_path)
    assert manifest["inputs"] == []
    assert _PROMPT not in (cap_dir / "capsule.yaml").read_text()


def test_at_the_standard_level_a_trace_is_kept_as_a_digest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "standard")
    list(_invoke(tmp_path, iter(_events()))["completion"])
    cap_dir, _ = _capsule(tmp_path)
    (orch, _guard) = _traces(cap_dir)
    assert "orchestrationTrace" not in orch
    assert orch["digest"].startswith("hmac-sha256:")
    assert _PROMPT not in (cap_dir / "bedrock-traces.jsonl").read_text()


def test_at_the_forensic_level_the_trace_payload_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "forensic")
    list(_invoke(tmp_path, iter(_events()))["completion"])
    cap_dir, _ = _capsule(tmp_path)
    (orch, _guard) = _traces(cap_dir)
    assert orch["orchestrationTrace"] == _ORCH


# ── (c) every way the stream can end leaves a truthful capsule ──────────────


def test_an_abandoned_stream_is_closed_as_partial(tmp_path: Path) -> None:
    completion = _invoke(tmp_path, iter(_events()))["completion"]
    next(completion)
    completion.close()  # the caller `break`s out of the loop
    _, manifest = _capsule(tmp_path)
    assert manifest["status"] == "partial"
    assert manifest["metadata"]["partial_reason"] == "abandoned"


class _ServiceStream:
    """Stands in for botocore's ``EventStream``: iterable, with its own ``close()``."""

    closed = False

    def __iter__(self) -> Iterator[dict[str, Any]]:
        yield from _events()

    def close(self) -> None:
        self.closed = True


def test_closing_the_completion_closes_the_services_stream(tmp_path: Path) -> None:
    source = _ServiceStream()
    completion = _invoke(tmp_path, source)["completion"]
    next(completion)
    completion.close()
    assert source.closed


def test_closing_before_the_first_read_closes_the_services_stream(tmp_path: Path) -> None:
    source = _ServiceStream()
    completion = _invoke(tmp_path, source)["completion"]
    completion.close()
    assert source.closed
    _, manifest = _capsule(tmp_path)
    assert manifest["status"] == "partial"


def test_a_completion_read_to_the_end_leaves_the_services_stream_alone(
    tmp_path: Path,
) -> None:
    source = _ServiceStream()
    assert len(list(_invoke(tmp_path, source)["completion"])) == len(_events())
    assert not source.closed


def test_a_stream_never_read_is_closed_when_dropped(tmp_path: Path) -> None:
    response = _invoke(tmp_path, iter(_events()))
    del response
    gc.collect()
    _, manifest = _capsule(tmp_path)
    assert manifest["status"] == "partial"


def test_a_stream_that_raises_mid_way_is_a_failure(tmp_path: Path) -> None:
    class Throttled(Exception):
        pass

    def stream() -> Iterator[dict[str, Any]]:
        yield _events()[0]
        raise Throttled("throttlingException: rate exceeded")

    completion = _invoke(tmp_path, stream())["completion"]
    with pytest.raises(Throttled):
        list(completion)
    _, manifest = _capsule(tmp_path)
    assert (manifest["status"], manifest["exit_code"]) == ("failure", 1)
    assert manifest["error"]["type"] == "Throttled"


def test_a_failed_invoke_call_is_captured_as_a_failure(tmp_path: Path) -> None:
    inner = MagicMock()
    inner.invoke_agent.side_effect = RuntimeError("AccessDenied")
    with pytest.raises(RuntimeError):
        _WrappedBedrockClient(inner, tmp_path).invoke_agent(agentId="AGENT1")
    _, manifest = _capsule(tmp_path)
    assert manifest["status"] == "failure"


# ── a failureTrace in a stream that ends normally ───────────────────────────


def _failure_event(collaborator: str | None = None) -> dict[str, Any]:
    event = _trace_event("failureTrace", {"failureReason": "the lambda timed out"})
    if collaborator:
        event["trace"]["collaboratorName"] = collaborator
    return event


_ANSWER = {"chunk": {"bytes": b"Sorry."}}


@pytest.mark.parametrize(
    "events",
    [
        [_failure_event()],
        [_failure_event(), _ANSWER],
        [_failure_event("billing")],
        [_ANSWER, _failure_event("billing")],
    ],
)
def test_a_failure_trace_is_a_failed_run(
    tmp_path: Path, events: list[dict[str, Any]]
) -> None:
    assert list(_invoke(tmp_path, iter(events))["completion"]) == events
    _, manifest = _capsule(tmp_path)
    assert (manifest["status"], manifest["exit_code"]) == ("failure", 1)
    assert manifest["error"]["type"] == "BedrockAgentFailureTrace"
    assert "lambda" not in manifest["error"]["message"]


def test_a_collaborator_failure_the_supervisor_answers_is_a_success(tmp_path: Path) -> None:
    list(_invoke(tmp_path, iter([_failure_event("billing"), _ANSWER]))["completion"])
    _, manifest = _capsule(tmp_path)
    assert manifest["status"] == "success"
    assert "error" not in manifest


def test_an_abandoned_stream_that_already_failed_is_a_failure(tmp_path: Path) -> None:
    completion = _invoke(tmp_path, iter([_failure_event(), _ANSWER]))["completion"]
    next(completion)
    completion.close()
    _, manifest = _capsule(tmp_path)
    assert manifest["status"] == "failure"


# ── a capture failure never costs the caller the agent's answer ──────────────


def test_a_failed_trace_write_does_not_break_the_stream(tmp_path: Path) -> None:
    with patch(
        "novafabric.capture.capsule.CapsuleWriter.append_jsonl",
        side_effect=OSError(28, "No space left on device"),
    ):
        events = list(_invoke(tmp_path, iter(_events()))["completion"])
    assert events == _events()
    _, manifest = _capsule(tmp_path)
    assert manifest["status"] == "success"
    assert manifest["metadata"]["dropped_traces"] == "2"
    assert "com.amazonaws.bedrock" not in (manifest.get("extensions") or {})


def test_an_unserialisable_trace_body_does_not_break_the_stream(tmp_path: Path) -> None:
    loop: dict[str, Any] = {}
    loop["self"] = loop
    event = _trace_event("orchestrationTrace", loop)
    events = list(_invoke(tmp_path, iter([event, {"chunk": {"bytes": b"Hi"}}]))["completion"])
    assert len(events) == 2
    _, manifest = _capsule(tmp_path)
    assert manifest["status"] == "success"
    assert manifest["metadata"]["dropped_traces"] == "1"


def test_a_run_with_every_trace_written_reports_no_loss(tmp_path: Path) -> None:
    list(_invoke(tmp_path, iter(_events()))["completion"])
    _, manifest = _capsule(tmp_path)
    assert "dropped_traces" not in manifest["metadata"]


# ── (d) a replayed process never invokes the deployed agent ──────────────────


@pytest.fixture
def replay_events(monkeypatch: pytest.MonkeyPatch) -> Iterator[MagicMock]:
    monkeypatch.setenv("NOVAFABRIC_REPLAY_MODE", "mocked")
    events = MagicMock()
    with patch("novafabric.capture.process_invocation._events", return_value=events):
        yield events


def _run_ends(events: MagicMock) -> list[tuple[int, str]]:
    return [
        (c.kwargs["exit_code"], c.kwargs["status"])
        for c in events.emit.call_args_list
        if c.args == ("adapter_run_end",)
    ]


@pytest.mark.parametrize("policy", ["fail", "warn"])
def test_under_replay_the_agent_is_not_invoked(
    tmp_path: Path, replay_events: MagicMock, monkeypatch: pytest.MonkeyPatch, policy: str
) -> None:
    log = tmp_path / "events.jsonl"
    monkeypatch.setenv("NOVAFABRIC_REPLAY_EVENTS_PATH", str(log))
    monkeypatch.setenv("NOVAFABRIC_REPLAY_DIVERGENCE_POLICY", policy)
    inner = MagicMock()

    with pytest.raises(ReplayUnsupportedSurfaceError):
        _WrappedBedrockClient(inner, tmp_path).invoke_agent(agentId="AGENT1")

    inner.invoke_agent.assert_not_called()
    assert _run_ends(replay_events) == [(1, "failure")]
    (refused,) = [json.loads(line) for line in log.read_text().splitlines()]
    assert (refused["event"], refused["policy"], refused["surface"]) == (
        "divergence", "fail", "invoke_agent",
    )
    assert not list(tmp_path.rglob("capsule.yaml"))


@pytest.mark.parametrize(
    "operation",
    ["invoke_inline_agent", "invoke_flow", "start_flow_execution", "invoke_code_interpreter"],
)
def test_under_replay_other_executing_operations_are_refused(
    operation: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVAFABRIC_REPLAY_MODE", "mocked")
    monkeypatch.setenv("NOVAFABRIC_REPLAY_EVENTS_PATH", str(tmp_path / "events.jsonl"))
    inner = MagicMock()
    client = _WrappedBedrockClient(inner, tmp_path)

    with pytest.raises(ReplayUnsupportedSurfaceError):
        getattr(client, operation)(sessionId="s1")
    client.list_sessions()

    getattr(inner, operation).assert_not_called()
    inner.list_sessions.assert_called_once_with()


def test_the_capsule_cannot_be_rerun_by_mocked_replay(tmp_path: Path) -> None:
    list(_invoke(tmp_path, iter(_events()))["completion"])
    _, manifest = _capsule(tmp_path)
    # With or without a recorded process invocation: older capsules carry one.
    assert "deployed agent" in str(not_reexecutable_reason(manifest))
    manifest["facets"] = {"process_invocation": {}}
    assert "deployed agent" in str(not_reexecutable_reason(manifest))


@pytest.mark.parametrize(
    "operation",
    [
        "process_payment", "capture_payment_intent", "delete_memory_record",
        "batch_delete_memory_records", "delete_agent_memory", "stop_runtime_session",
        "end_session", "retrieve_and_generate", "get_resource_api_key",
        "generate_presigned_url", "_make_api_call", "an_operation_added_later",
    ],
)
def test_under_replay_a_call_that_is_not_a_known_read_is_refused(
    operation: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = tmp_path / "events.jsonl"
    monkeypatch.setenv("NOVAFABRIC_REPLAY_MODE", "mocked")
    monkeypatch.setenv("NOVAFABRIC_REPLAY_EVENTS_PATH", str(log))
    monkeypatch.setenv("NOVAFABRIC_REPLAY_DIVERGENCE_POLICY", "warn")
    inner = MagicMock()
    client = _WrappedBedrockClient(inner, tmp_path)

    with pytest.raises(ReplayUnsupportedSurfaceError, match="not a known read"):
        getattr(client, operation)(sessionId="s1")

    assert inner.method_calls == []
    (refused,) = [json.loads(line) for line in log.read_text().splitlines()]
    assert (refused["event"], refused["surface"]) == ("divergence", operation)


def test_under_replay_a_read_is_sent_and_named_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = tmp_path / "events.jsonl"
    monkeypatch.setenv("NOVAFABRIC_REPLAY_MODE", "mocked")
    monkeypatch.setenv("NOVAFABRIC_REPLAY_EVENTS_PATH", str(log))
    inner = MagicMock()
    client = _WrappedBedrockClient(inner, tmp_path)

    client.list_memory_records(memoryId="m1")
    client.list_memory_records(memoryId="m2")
    client.can_paginate("list_sessions")

    assert inner.list_memory_records.call_count == 2
    named = [json.loads(line) for line in log.read_text().splitlines()]
    assert [(e["event"], e["what"]) for e in named] == [
        ("live_reach", "Bedrock list_memory_records"),
    ]


def test_under_replay_only_a_reads_paginator_is_given(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVAFABRIC_REPLAY_MODE", "mocked")
    monkeypatch.setenv("NOVAFABRIC_REPLAY_EVENTS_PATH", str(tmp_path / "events.jsonl"))
    inner = MagicMock()
    client = _WrappedBedrockClient(inner, tmp_path)

    client.get_paginator("list_sessions")
    with pytest.raises(ReplayUnsupportedSurfaceError):
        client.get_paginator("rerank")

    inner.get_paginator.assert_called_once_with("list_sessions")


def test_outside_a_replay_every_call_is_passed_through(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("NOVAFABRIC_REPLAY_MODE", raising=False)
    inner = MagicMock()

    _WrappedBedrockClient(inner, tmp_path).process_payment(amount="1")

    inner.process_payment.assert_called_once_with(amount="1")


def test_every_listed_read_is_an_operation_of_a_bedrock_service() -> None:
    botocore_session = pytest.importorskip("botocore.session")
    from botocore import xform_name

    session = botocore_session.get_session()
    known: set[str] = set()
    for service in ("bedrock-agentcore", "bedrock-agent-runtime"):
        if service not in session.get_available_services():
            pytest.skip(f"this botocore has no {service} model")
        model = session.get_service_model(service)
        known |= {xform_name(name) for name in model.operation_names}

    assert bedrock_agentcore._READS <= known
