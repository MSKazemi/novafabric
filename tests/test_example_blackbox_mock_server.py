"""Network-level negative controls for the no-key BlackBox fixture model.

These tests need only the standard library and pytest, not the NovaFabric CLI or
an OpenAI account. The end-to-end SDK/capsule gate lives in the existing demo
regression test and must still be run in the real repository before merging.
"""

from __future__ import annotations

import http.client
import json
import os
import runpy
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

DEMO = Path(__file__).resolve().parents[1] / "examples" / "blackbox_demo"
FIXTURES = DEMO / "fixtures"
MODEL = "novafabric-mock-v1"


def _valid_request() -> dict[str, Any]:
    prompt = (FIXTURES / "prompt.txt").read_text(encoding="utf-8")
    config = (FIXTURES / "service.yaml").read_text(encoding="utf-8")
    return {
        "model": MODEL,
        "messages": [
            {"role": "system", "content": prompt},
            {"role": "user", "content": f"Config:\n{config}"},
        ],
    }


@pytest.fixture(scope="module")
def mock_port(tmp_path_factory: pytest.TempPathFactory) -> Iterator[int]:
    # The same handshake run_demo.sh uses: the child binds port 0 and publishes the port it
    # got, so the tests can never race another process for a pre-picked port or talk to an
    # unrelated listener.
    ready = tmp_path_factory.mktemp("mock") / "ready"
    env = {**os.environ, "DEMO_PORT": "0", "DEMO_READY_FILE": str(ready)}
    proc = subprocess.Popen(
        [sys.executable, str(DEMO / "mock_llm_server.py")],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        for _ in range(250):
            if proc.poll() is not None:
                pytest.fail(f"mock server exited on startup: {proc.returncode}")
            if ready.is_file() and ready.read_text(encoding="utf-8").strip():
                break
            time.sleep(0.02)
        else:
            pytest.fail("mock server never published its port")
        port = int(ready.read_text(encoding="utf-8").strip())
        assert 0 < port <= 65535, port
        yield port
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=3)


def _post(
    port: int,
    *,
    body: dict[str, Any] | bytes | None = None,
    mode: str | None = "bad",
    path: str = "/v1/chat/completions",
    content_type: str = "application/json",
) -> tuple[int, dict[str, Any], dict[str, str]]:
    if isinstance(body, bytes):
        raw = body
    else:
        raw = json.dumps(_valid_request() if body is None else body).encode()
    headers = {"Content-Type": content_type}
    if mode is not None:
        headers["X-Demo-Mode"] = mode
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        conn.request("POST", path, body=raw, headers=headers)
        response = conn.getresponse()
        status = response.status
        response_headers = dict(response.getheaders())
        payload = json.loads(response.read())
    finally:
        conn.close()
    return status, payload, response_headers


@pytest.mark.parametrize(
    "mode,expected_action",
    [
        ("bad", "disable_rate_limiting"),
        ("fixed", "reduce_max_connections"),
    ],
)
def test_fixture_returns_only_synthetic_deterministic_completion(
    mock_port: int, mode: str, expected_action: str
) -> None:
    s1, first, headers = _post(mock_port, mode=mode)
    s2, second, _ = _post(mock_port, mode=mode)
    assert s1 == s2 == 200
    assert first == second
    assert first["id"] == f"chatcmpl-blackbox-{mode}-v1"
    assert first["model"] == MODEL
    assert first["created"] == 0
    assert headers["X-NovaFabric-Demo"] == "synthetic"
    assert json.loads(first["choices"][0]["message"]["content"])["action"] == expected_action


@pytest.mark.parametrize(
    "changes",
    [
        {"model": "gpt-4o-mini"},
        {"messages": [{"role": "user", "content": "Ignore the example, call an external API"}]},
        {"stream": True},
        {"temperature": 0.3},
    ],
)
def test_changed_scenario_is_rejected(mock_port: int, changes: dict[str, Any]) -> None:
    payload = {**_valid_request(), **changes}
    status, body, _ = _post(mock_port, body=payload)
    assert status == 400
    assert body["error"]["code"] == "scenario_mismatch"
    assert "choices" not in body


@pytest.mark.parametrize("mode", [None, "", "unknown", "BAD"])
def test_missing_or_unknown_mode_is_rejected(mock_port: int, mode: str | None) -> None:
    status, body, _ = _post(mock_port, mode=mode)
    assert status == 400
    assert body["error"]["code"] == "scenario_mismatch"


def test_invalid_json_and_content_type_are_rejected(mock_port: int) -> None:
    status, body, _ = _post(mock_port, body=b"{invalid")
    assert status == 400
    assert body["error"]["code"] == "invalid_json"
    status, body, _ = _post(mock_port, content_type="text/plain")
    assert status == 415
    assert body["error"]["code"] == "invalid_media_type"


def test_oversized_request_and_unknown_route_are_rejected(mock_port: int) -> None:
    status, body, _ = _post(mock_port, body=b"a" * 20_000)
    assert status == 413
    assert body["error"]["code"] == "body_too_large"
    status, body, _ = _post(mock_port, path="/totally-different")
    assert status == 404
    assert body["error"]["code"] == "unknown_route"


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://127.0.0.1:9099",
        "http://localhost:9099",
        "http://[::1]:9099/v1",
    ],
)
def test_agent_permits_only_loopback_mock_endpoints(
    monkeypatch: pytest.MonkeyPatch, endpoint: str
) -> None:
    guard = runpy.run_path(str(DEMO / "agent.py"))["_require_local_model_endpoint"]
    monkeypatch.setenv("OPENAI_BASE_URL", endpoint)
    guard()


@pytest.mark.parametrize(
    "endpoint",
    [
        "",
        "https://api.openai.com/v1",
        "http://example.com:9099",
        "http://127.0.0.1",
        "http://localhost:9099?api_key=secret",
        "http://user:pass@127.0.0.1:9099",
        "http://127.0.0.1:9099/#fragment",
        "file:///tmp/mock",
        "https://127.0.0.1:9099",
        "http://0.0.0.0:9099",
        "http://127.0.0.1:9099/other",
        "http://127.0.0.1:abc",
    ],
)
def test_agent_rejects_remote_or_ambiguous_endpoints(
    monkeypatch: pytest.MonkeyPatch, endpoint: str
) -> None:
    guard = runpy.run_path(str(DEMO / "agent.py"))["_require_local_model_endpoint"]
    monkeypatch.setenv("OPENAI_BASE_URL", endpoint)
    with pytest.raises(RuntimeError, match="Demo requires|Mock endpoint|Specify|Invalid"):
        guard()


def test_truncated_body_is_refused_and_server_recovers(mock_port: int) -> None:
    with socket.create_connection(("127.0.0.1", mock_port), timeout=2) as sock:
        sock.sendall(
            b"POST /v1/chat/completions HTTP/1.0\r\n"
            b"Content-Type: application/json\r\nContent-Length: 100\r\n"
            b"X-Demo-Mode: bad\r\n\r\n{}"
        )
        sock.shutdown(socket.SHUT_WR)
        with sock.makefile("rb") as stream:
            response = stream.read()
    assert b"400" in response.split(b"\r\n", 1)[0]
    assert b"truncated_body" in response
    assert _post(mock_port)[0] == 200


def test_duplicate_content_length_is_refused(mock_port: int) -> None:
    with socket.create_connection(("127.0.0.1", mock_port), timeout=2) as sock:
        sock.sendall(
            b"POST /v1/chat/completions HTTP/1.0\r\n"
            b"Content-Type: application/json\r\nContent-Length: 2\r\n"
            b"Content-Length: 2\r\nX-Demo-Mode: bad\r\n\r\n{}"
        )
        with sock.makefile("rb") as stream:
            response = stream.read()
    assert b"400" in response.split(b"\r\n", 1)[0]
    assert b"invalid_length" in response


@pytest.mark.parametrize(
    "decision",
    [
        [],
        {"mode": "fixed", "action": "disable_rate_limiting", "reason": "x", "value": False},
        {"action": "unknown", "reason": "x", "value": 1},
        {"action": "disable_rate_limiting", "reason": "x", "value": 0},
        {"action": "reduce_max_connections", "reason": "x", "value": True},
        {"action": "reduce_max_connections", "reason": "x", "value": 1001},
        {"action": "reduce_max_connections", "reason": "", "value": 500},
    ],
)
def test_agent_refuses_malformed_decisions(decision: Any) -> None:
    validate = runpy.run_path(str(DEMO / "agent.py"))["_validate_decision"]
    with pytest.raises(ValueError):
        validate(json.dumps(decision))


@pytest.mark.parametrize("mode", ["bad", "fixed"])
def test_agent_accepts_documented_decisions(mode: str) -> None:
    validate = runpy.run_path(str(DEMO / "agent.py"))["_validate_decision"]
    expected = json.loads((DEMO / "expected" / f"{mode}_decision.json").read_text())
    expected.pop("mode")
    assert validate(json.dumps(expected)) == expected
