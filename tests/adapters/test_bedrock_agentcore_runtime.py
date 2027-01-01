"""Capture of AgentCore's ``invoke_agent_runtime``, with a fake client: no AWS call."""

from __future__ import annotations

import gc
import io
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
import yaml

pytest.importorskip("botocore")

from botocore.response import StreamingBody  # noqa: E402

from novafabric.adapters import _bedrock_agentcore_runtime as runtime  # noqa: E402
from novafabric.adapters.bedrock_agentcore import _WrappedBedrockClient  # noqa: E402
from novafabric.replay._errors import ReplayUnsupportedSurfaceError  # noqa: E402
from novafabric.replay._replayability import not_reexecutable_reason  # noqa: E402

_PROMPT = "my secret plan for Q4"
_ANSWER = "the answer is forty-two"
_ACCOUNT = "123456789012"
_ARN = f"arn:aws:bedrock-agentcore:us-east-1:{_ACCOUNT}:runtime/planner-AbC123"
_SESSION = "session-" + "a" * 32
_LINES = f'data: "{_ANSWER}"\n\ndata: "done"\n'.encode()


@pytest.fixture(autouse=True)
def _no_real_hooks() -> Iterator[None]:
    with (
        patch("novafabric.adapters._capsule.capture_environment", return_value={}),
        patch("novafabric.capture.hooks.install_all"),
        patch("novafabric.capture.hooks.uninstall_all"),
    ):
        yield


def _response(data: bytes, content_type: str = "application/json") -> dict[str, Any]:
    return {
        "response": StreamingBody(io.BytesIO(data), str(len(data))),
        "contentType": content_type,
        "statusCode": 200,
        "runtimeSessionId": _SESSION,
        "traceId": "Root=1-abc",
    }


def _invoke(tmp_path: Path, response: Any, **extra: Any) -> tuple[MagicMock, dict[str, Any]]:
    inner = MagicMock()
    inner.invoke_agent_runtime.return_value = response
    client = _WrappedBedrockClient(inner, tmp_path)
    kwargs: dict[str, Any] = {
        "agentRuntimeArn": _ARN,
        "payload": json.dumps({"prompt": _PROMPT}).encode(),
        "runtimeUserId": "user@example.com",
        **extra,
    }
    return inner, client.invoke_agent_runtime(**kwargs)


def _capsule(tmp_path: Path) -> tuple[Path, dict[str, Any]]:
    (manifest_path,) = tmp_path.rglob("capsule.yaml")
    return manifest_path.parent, yaml.safe_load(manifest_path.read_text())


def _record(cap_dir: Path) -> dict[str, Any]:
    (line,) = (cap_dir / "agentcore-invocations.jsonl").read_text().splitlines()
    return dict(json.loads(line))


def test_the_caller_reads_the_same_bytes_and_the_run_is_captured(tmp_path: Path) -> None:
    data = json.dumps({"answer": _ANSWER}).encode()

    inner, response = _invoke(tmp_path, _response(data))

    assert isinstance(response["response"], StreamingBody)
    assert response["response"].read() == data
    assert response["contentType"] == "application/json"
    sent = inner.invoke_agent_runtime.call_args.kwargs
    assert sent["runtimeUserId"] == "user@example.com"  # passed on unchanged
    cap_dir, manifest = _capsule(tmp_path)
    assert manifest["status"] == "success"
    assert manifest["command"] == ["@bedrock-agentcore-runtime:planner-AbC123"]
    ref = manifest["extensions"]["com.amazonaws.bedrock_agentcore"]["invocations_ref"]
    assert ref == "agentcore-invocations.jsonl"
    record = _record(cap_dir)
    assert record["response_bytes"] == len(data)
    assert record["response_complete"] is True
    assert record["status_code"] == 200


def test_the_capsule_cannot_be_rerun_by_mocked_replay(tmp_path: Path) -> None:
    # A re-run would call the deployed agent: nothing in replay serves that call.
    _, response = _invoke(tmp_path, _response(b"{}"))
    response["response"].read()

    _, manifest = _capsule(tmp_path)
    assert "process_invocation" not in (manifest.get("facets") or {})
    assert "deployed agent" in str(not_reexecutable_reason(manifest))


def test_the_account_the_user_and_the_session_id_are_not_recorded(tmp_path: Path) -> None:
    _, response = _invoke(tmp_path, _response(b"{}"))
    response["response"].read()

    cap_dir, _ = _capsule(tmp_path)
    for name in ("capsule.yaml", "agentcore-invocations.jsonl"):
        text = (cap_dir / name).read_text()
        for secret in (_ACCOUNT, "user@example.com", _SESSION):
            assert secret not in text, (name, secret)


@pytest.mark.parametrize("read", ["iter_lines", "iter_chunks", "sized"])
def test_every_way_of_reading_to_the_end_closes_the_run(tmp_path: Path, read: str) -> None:
    _, response = _invoke(tmp_path, _response(_LINES, "text/event-stream"))
    body = response["response"]

    if read == "iter_lines":
        assert list(body.iter_lines(chunk_size=10)) == _LINES.splitlines()
    elif read == "iter_chunks":
        assert b"".join(body.iter_chunks(7)) == _LINES
    else:
        assert b"".join(iter(lambda: body.read(5), b"")) == _LINES

    cap_dir, manifest = _capsule(tmp_path)
    assert manifest["status"] == "success"
    assert _record(cap_dir)["response_bytes"] == len(_LINES)


@pytest.mark.parametrize("read", ["lines", "readline", "readlines", "stream", "data"])
def test_reading_inside_a_with_block_still_works_and_is_recorded(
    tmp_path: Path, read: str
) -> None:
    data = b'data: "a\rb"\n\ndata: "done"\n'
    _, response = _invoke(tmp_path, _response(data, "text/event-stream"))

    with response["response"] as stream:
        if read == "lines":
            assert list(stream) == io.BytesIO(data).readlines()
        elif read == "readline":
            assert list(iter(stream.readline, b"")) == io.BytesIO(data).readlines()
        elif read == "readlines":
            assert stream.readlines() == io.BytesIO(data).readlines()
        elif read == "stream":
            assert b"".join(stream.stream(7)) == data
        else:
            assert stream.data == data

    cap_dir, manifest = _capsule(tmp_path)
    assert manifest["status"] == "success"
    assert _record(cap_dir)["response_bytes"] == len(data)


@pytest.mark.parametrize(
    ("level", "kept"), [("standard", False), ("forensic", True)]
)
def test_bodies_follow_the_capture_level(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, level: str, kept: bool
) -> None:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", level)
    _, response = _invoke(tmp_path, _response(json.dumps({"answer": _ANSWER}).encode()))
    response["response"].read()

    cap_dir, _ = _capsule(tmp_path)
    text = (cap_dir / "agentcore-invocations.jsonl").read_text()
    assert (_PROMPT in text) is kept
    assert (_ANSWER in text) is kept
    record = _record(cap_dir)
    if kept:
        assert record["response_body"] == {"answer": _ANSWER}
    else:
        assert record["response_digest"]["digest"].startswith("hmac-sha256:")


@pytest.mark.parametrize("how", ["close", "drop"])
def test_a_body_that_is_not_read_to_the_end_is_a_partial_run(tmp_path: Path, how: str) -> None:
    _, response = _invoke(tmp_path, _response(_LINES, "text/event-stream"))
    assert response["response"].read(4) == _LINES[:4]

    if how == "close":
        response["response"].close()
    else:
        del response
        gc.collect()

    cap_dir, manifest = _capsule(tmp_path)
    assert manifest["status"] == "partial"
    assert manifest["metadata"]["partial_reason"] == "abandoned"
    assert _record(cap_dir)["response_complete"] is False


def test_a_truncated_body_fails_the_run_and_the_error_reaches_the_caller(tmp_path: Path) -> None:
    from botocore.exceptions import IncompleteReadError

    short = _response(b"abc")
    short["response"] = StreamingBody(io.BytesIO(b"abc"), "10")
    _, response = _invoke(tmp_path, short)

    with pytest.raises(IncompleteReadError):
        response["response"].read()

    _, manifest = _capsule(tmp_path)
    assert manifest["status"] == "failure"


def test_a_call_that_raises_is_a_failed_run_without_a_response(tmp_path: Path) -> None:
    inner = MagicMock()
    inner.invoke_agent_runtime.side_effect = RuntimeError("throttled")
    client = _WrappedBedrockClient(inner, tmp_path)

    with pytest.raises(RuntimeError, match="throttled"):
        client.invoke_agent_runtime(agentRuntimeArn=_ARN, payload=b"{}")

    cap_dir, manifest = _capsule(tmp_path)
    assert manifest["status"] == "failure"
    record = _record(cap_dir)
    assert "response_bytes" not in record
    assert record["request_bytes"] == 2


def test_a_payload_that_is_a_file_is_not_read(tmp_path: Path) -> None:
    payload = io.BytesIO(b'{"prompt": "x"}')

    _, response = _invoke(tmp_path, _response(b"{}"), payload=payload)
    response["response"].read()

    assert payload.tell() == 0
    cap_dir, _ = _capsule(tmp_path)
    assert _record(cap_dir)["request_omitted"] == "the payload is not bytes, so it was not read"


def test_a_long_body_is_counted_and_not_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runtime, "BODY_MAX_BYTES", 8)
    _, response = _invoke(tmp_path, _response(b"x" * 100, "text/plain"))

    assert response["response"].read() == b"x" * 100

    cap_dir, _ = _capsule(tmp_path)
    record = _record(cap_dir)
    assert record["response_bytes"] == 100
    assert "over the 8-byte limit" in record["response_omitted"]


def test_a_failed_record_write_does_not_break_the_call(tmp_path: Path) -> None:
    _, response = _invoke(tmp_path, _response(b"{}"))

    with patch(
        "novafabric.capture.capsule.CapsuleWriter.append_jsonl", side_effect=OSError("full")
    ):
        assert response["response"].read() == b"{}"

    _, manifest = _capsule(tmp_path)
    assert manifest["metadata"]["dropped_invocations"] == "1"


def test_under_replay_the_deployed_agent_is_not_invoked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVAFABRIC_REPLAY_MODE", "mocked")
    monkeypatch.setenv("NOVAFABRIC_REPLAY_EVENTS_PATH", str(tmp_path / "events.jsonl"))

    inner = MagicMock()

    with pytest.raises(ReplayUnsupportedSurfaceError):
        _WrappedBedrockClient(inner, tmp_path).invoke_agent_runtime(agentRuntimeArn=_ARN)

    inner.invoke_agent_runtime.assert_not_called()
    assert not list(tmp_path.rglob("capsule.yaml"))


def test_a_classic_agents_client_gains_no_method(tmp_path: Path) -> None:
    client = _WrappedBedrockClient(MagicMock(spec=["invoke_agent"]), tmp_path)

    assert not hasattr(client, "invoke_agent_runtime")
