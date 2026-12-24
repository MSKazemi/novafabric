"""A credential in the query of a request URL (``?key=``, as Gemini clients send it) is not
in the capsule: a standalone proxy masks the record before it appends it, and under ``nova
capture`` the scan that finishes the capsule does. Every credential here is synthetic.
"""
from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner

from novafabric.capture.secrets import SecretScannerV0
from novafabric.cli.main import app
from novafabric.proxy.api_proxy import ApiProxy
from novafabric.proxy.mcp_proxy import MCPHttpProxy

#: One with the shape a scanner rule names, and one known by its parameter name only.
SHAPED = "AI" + "za" + "SyNOTAREAL0synthetic1value2for3test"
OPAQUE = "notareal0" + "synthetic1"
CREDENTIALS = pytest.mark.parametrize("credential", [SHAPED, OPAQUE], ids=["shaped", "opaque"])

runner = CliRunner()


@pytest.fixture(autouse=True)
def outside_capture(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NOVAFABRIC_SPAN_ID", raising=False)
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)


def _unreachable(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError(f"cannot reach {request.url}")


def _redirect(request: httpx.Request) -> httpx.Response:
    return httpx.Response(
        302, headers={"location": f"https://other.invalid{request.url.raw_path.decode()}"}
    )


def _refusal(request: httpx.Request) -> httpx.Response:
    message = {"role": "assistant", "content": f"cannot serve {request.url}"}
    return httpx.Response(200, json={"id": "x", "choices": [{"index": 0, "message": message}]})


def _error_event(request: httpx.Request) -> httpx.Response:
    chunk = {"choices": [{"index": 0, "delta": {"content": f"cannot serve {request.url}"}}]}
    return httpx.Response(
        200, headers={"content-type": "text/event-stream"},
        content=f"data: {json.dumps(chunk)}\n\n".encode(),
    )


Upstream = Callable[[httpx.Request], httpx.Response]
UPSTREAMS = pytest.mark.parametrize(
    "upstream", [_unreachable, _redirect, _refusal, _error_event]
)


class _Sink:
    def start(self, *_: Any) -> None:
        return

    def write(self, data: bytes) -> None:
        return

    def end(self) -> None:
        return


def _call(monkeypatch: pytest.MonkeyPatch, upstream: Upstream, credential: str) -> list[str]:
    """Make ``nova api-proxy`` serve one call and one streamed call, then stop."""
    seen: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return upstream(request)

    def run(self: ApiProxy) -> int:
        self._client._transport = httpx.MockTransport(handle)
        self._client._mounts = {}
        path = f"/v1beta/models/m:generateContent?key={credential}&alt=json"
        self._handle_request("POST", path, {}, b'{"contents":[]}')
        self._relay_stream(path, {}, b'{"contents":[]}', _Sink())
        return 0

    monkeypatch.setattr(ApiProxy, "run", run)
    return seen


def _text(capsule: Path) -> str:
    return "".join(p.read_text() for p in capsule.rglob("*") if p.is_file())


@UPSTREAMS
@CREDENTIALS
def test_a_standalone_api_proxy_records_no_query_credential(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, upstream: Upstream, credential: str
) -> None:
    seen = _call(monkeypatch, upstream, credential)
    capsule = tmp_path / "cap"

    result = runner.invoke(
        app, ["api-proxy", "--capsule-dir", str(capsule), "--upstream-url", "http://up.invalid"]
    )

    assert result.exit_code == 0, result.output
    assert credential not in _text(capsule)
    assert credential not in result.output
    records = [json.loads(x) for x in (capsule / "model-calls.jsonl").read_text().splitlines()]
    assert len(records) == 2
    assert all("key=[REDACTED:" in r["endpoint"] for r in records)
    assert len(seen) == 2 and all(credential in url for url in seen)  # sent as it came


@UPSTREAMS
@CREDENTIALS
def test_the_scan_that_finishes_a_capture_masks_a_query_credential(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, upstream: Upstream, credential: str
) -> None:
    _call(monkeypatch, upstream, credential)
    capsule = tmp_path / "cap"
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(capsule))
    monkeypatch.setenv("NOVAFABRIC_SPAN_ID", "0123456789abcdef")
    result = runner.invoke(app, ["api-proxy", "--upstream-url", "http://up.invalid"])
    assert result.exit_code == 0, result.output

    SecretScannerV0(capsule_dir=capsule, run_id="cap", all_streams=True).scan_and_redact()

    assert credential not in _text(capsule)
    assert "key=[REDACTED:" in _text(capsule)


@CREDENTIALS
def test_a_standalone_mcp_http_proxy_records_no_query_credential(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, credential: str
) -> None:
    def post(url: str, **_: Any) -> httpx.Response:
        raise httpx.ConnectError(f"cannot reach {url}")

    def run(self: MCPHttpProxy) -> int:
        params = {"name": "t", "arguments": {}}
        call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params}
        self._handle_request_bytes(json.dumps(call).encode())
        return 0

    monkeypatch.setattr(httpx, "post", post)
    monkeypatch.setattr(MCPHttpProxy, "run", run)
    capsule = tmp_path / "cap"

    result = runner.invoke(app, [
        "mcp-proxy", "--capsule-dir", str(capsule), "--listen", "127.0.0.1:8765",
        "--upstream-url", f"http://up.invalid/mcp?key={credential}",
    ])

    assert result.exit_code == 0, result.output
    assert credential not in _text(capsule)
    assert credential not in result.output
    [record] = (capsule / "tool-calls.jsonl").read_text().splitlines()
    assert "cannot reach http://up.invalid/mcp?key=[REDACTED:" in record
