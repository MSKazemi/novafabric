"""``nova api-proxy`` and ``nova mcp-proxy`` outside ``nova capture``: nothing scans the
capsule afterwards, so a record is redacted before it is appended.

Every credential here is synthetic.
"""
from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.proxy.api_proxy import ApiProxy
from novafabric.proxy.mcp_proxy import MCPHttpProxy, MCPProxy

runner = CliRunner()

KEY = "sk-" + "ant-api03-" + "NOTAREAL0synthetic1value2for3tests"
PW = "synthetic-pw-NOT-REAL"
THREAD = "0123456789abcdef"


@pytest.fixture(autouse=True)
def outside_capture(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NOVAFABRIC_SPAN_ID", raising=False)
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)


def _records(capsule: Path, name: str) -> list[dict[str, Any]]:
    text = (capsule / name).read_text()
    assert KEY not in text
    return [json.loads(line) for line in text.splitlines()]


def _one_api_call(
    monkeypatch: pytest.MonkeyPatch, seen: list[httpx.Request], *, fail: bool = False
) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if fail:
            raise httpx.ConnectError(f"cannot reach {request.url}")
        return httpx.Response(200, json={
            "id": "msg_1", "model": "m", "content": [{"type": "text", "text": f"key {KEY}"}],
        })

    def run(self: ApiProxy) -> int:
        self._client._transport = httpx.MockTransport(handle)
        self._client._mounts = {}
        body = json.dumps({"model": "m", "messages": [{"role": "user", "content": KEY}]})
        status, out, _ = self._handle_request("POST", "/v1/messages", {}, body.encode())
        self.client_saw = (status, out)
        print(out.decode())
        return 0

    monkeypatch.setattr(ApiProxy, "run", run)


def test_api_proxy_redacts_before_append(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = tmp_path / "cap"
    seen: list[httpx.Request] = []
    _one_api_call(monkeypatch, seen)
    result = runner.invoke(
        app, ["api-proxy", "--capsule-dir", str(capsule), "--upstream-url", "http://up.invalid"]
    )
    assert result.exit_code == 0, result.output
    (record,) = _records(capsule, "model-calls.jsonl")
    assert record["gen_ai.request.messages"][0]["content"] == "[REDACTED:anthropic-api-key]"
    assert KEY in result.output  # the client still gets the reply as sent


def test_api_proxy_under_capture_leaves_redaction_to_finalize(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = tmp_path / "cap"
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(capsule))
    monkeypatch.setenv("NOVAFABRIC_SPAN_ID", THREAD)
    _one_api_call(monkeypatch, [])
    result = runner.invoke(app, ["api-proxy", "--upstream-url", "http://up.invalid"])
    assert result.exit_code == 0, result.output
    # Finalisation scans it and records the finding in the proof.
    assert KEY in (capsule / "model-calls.jsonl").read_text()


@pytest.mark.parametrize("fail", [False, True])
def test_upstream_userinfo_is_neither_shown_nor_recorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fail: bool,
    caplog: pytest.LogCaptureFixture,
) -> None:
    capsule = tmp_path / "cap"
    seen: list[httpx.Request] = []
    _one_api_call(monkeypatch, seen, fail=fail)
    result = runner.invoke(app, [
        "api-proxy", "--capsule-dir", str(capsule),
        "--upstream-url", f"http://bob:{PW}@up.invalid:8443/base",
    ])
    assert result.exit_code == 0, result.output
    assert PW not in result.output
    assert "http://up.invalid:8443/base" in result.output
    assert PW not in (capsule / "model-calls.jsonl").read_text()
    assert PW not in caplog.text
    # The upstream still gets the credentials, as httpx sends userinfo.
    assert str(seen[0].url) == "http://up.invalid:8443/base/v1/messages"
    assert seen[0].headers["authorization"] == httpx.BasicAuth("bob", PW)._auth_header


def test_api_proxy_refuses_a_non_http_upstream_without_echoing_the_password(
    tmp_path: Path,
) -> None:
    result = runner.invoke(app, [
        "api-proxy", "--capsule-dir", str(tmp_path / "cap"),
        "--upstream-url", f"ftp://bob:{PW}@up.invalid",
    ])
    assert result.exit_code != 0
    assert PW not in result.output + repr(result.exception)


def _rpc(**message: Any) -> bytes:
    return (json.dumps({"jsonrpc": "2.0", **message}) + "\n").encode()


_CALL = {"id": 1, "method": "tools/call", "params": {"name": "t", "arguments": {"k": KEY}}}
_ASK = {"id": 2, "method": "elicitation/inputRequired", "params": {"message": "key?"}}
_REPLY = {"id": 2, "method": "elicitation/inputResponses", "params": {"value": KEY}}


def test_mcp_stdio_proxy_redacts_calls_and_elicitation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def run(self: MCPProxy) -> int:
        self._client_out = io.BytesIO()
        self._inspect_client_message(_rpc(**_CALL))
        self._inspect_server_message(_rpc(**_ASK))
        self._inspect_client_message(_rpc(**_REPLY))
        self._inspect_server_message(_rpc(id=1, result={"content": [{"text": KEY}]}))
        return 0

    monkeypatch.setattr(MCPProxy, "run", run)
    capsule = tmp_path / "cap"
    result = runner.invoke(app, ["mcp-proxy", "--capsule-dir", str(capsule), "--", "server"])
    assert result.exit_code == 0, result.output
    records = _records(capsule, "tool-calls.jsonl")
    assert [r.get("mcp_method") for r in records] == [
        "elicitation/inputRequired", "elicitation/inputResponses", None,
    ]
    assert records[-1]["arguments"] == {"k": "[REDACTED:anthropic-api-key]"}

    from novafabric.capture.content_digest import cached_digest_key, keyed_digest

    # Keyed, and over the redacted payload, so it cannot confirm a guess.
    redacted = json.dumps({"value": "[REDACTED:anthropic-api-key]"}, separators=(",", ":"))
    assert records[1]["payload_digest"] == "hmac-sha256:" + keyed_digest(
        cached_digest_key(), redacted, domain="mcp.input_response.v1"
    )


def test_mcp_http_proxy_redacts_before_append(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def post(url: str, **_: Any) -> httpx.Response:
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": {"t": KEY}})

    def run(self: MCPHttpProxy) -> int:
        self._handle_request_bytes(_rpc(**_CALL))
        return 0

    monkeypatch.setattr(httpx, "post", post)
    monkeypatch.setattr(MCPHttpProxy, "run", run)
    capsule = tmp_path / "cap"
    result = runner.invoke(app, [
        "mcp-proxy", "--capsule-dir", str(capsule),
        "--listen", "127.0.0.1:8765", "--upstream-url", "http://up.invalid/mcp",
    ])
    assert result.exit_code == 0, result.output
    (record,) = _records(capsule, "tool-calls.jsonl")
    assert record["result"] == {"t": "[REDACTED:anthropic-api-key]"}
