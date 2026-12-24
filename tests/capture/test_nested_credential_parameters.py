"""A nested parameter (``user[password]=``) is masked by its innermost name.

In a recorded request URL, through each HTTP hook, and in any captured text. The names
come from one list, which the support-bundle redactor reads as well.
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from novafabric.capture._url_params import NESTED_CREDENTIAL_PARAMS, innermost_name
from novafabric.capture.capsule import CapsuleWriter
from novafabric.capture.events import _url_for_record
from novafabric.capture.hooks._aiohttp import AiohttpHook
from novafabric.capture.hooks._httpx import HttpxHook
from novafabric.capture.hooks._requests import RequestsHook
from novafabric.capture.hooks._urllib3 import Urllib3Hook
from novafabric.capture.secrets import SecretScannerV0, redact_secrets_in_text
from novafabric.support_bundle._redact import redact_line

_VALUE = "NOTREAL0" + "token1value"
_MARK = "[REDACTED:url-credential]"
_RUN_ID = "01HXNESTEDPARAM00000000000"

_SECRET = [
    "user[password]", "user%5Bpassword%5D", "user%5bPassword%5d", "auth[token]", "token[]",
    "token[0]", "token%5B%5D", "a[b][client_secret]", "a[0][secret]", "user[password][]",
    "a%5B0%5D%5Bapi_key%5D%5B1%5D", "oauth[access_token]", "[password]",
    "user[password_confirmation]", "user%5Bcurrent_password%5D", "session_token[]",
]
_PLAIN = [
    "token_filter[status]", "token_filter%5Bstatus%5D", "filter[key]", "filter%5Bkey%5D",
    "filter[code]", "key[]", "password[hint]", "sort[tokens]", "user[password]x", "a[0][]",
]


@pytest.mark.parametrize("name", _SECRET)
def test_a_nested_credential_is_masked(name: str) -> None:
    url = f"https://h.example/v1?a=1&{name}={_VALUE}&b=2"
    masked = f"https://h.example/v1?a=1&{name}={_MARK}&b=2"
    assert _url_for_record(url) == masked
    assert redact_secrets_in_text(url) == masked
    assert redact_secrets_in_text(masked) == masked
    message = f"Max retries exceeded with url: /v1?{name}={_VALUE} (Caused by X)"
    assert _VALUE not in redact_secrets_in_text(message)
    assert _VALUE not in redact_secrets_in_text(json.dumps({"form": f"a=1&{name}={_VALUE}"}))
    assert _VALUE not in redact_line(message)


@pytest.mark.parametrize("name", _PLAIN)
def test_a_nested_plain_parameter_is_kept(name: str) -> None:
    url = f"https://h.example/v1?{name}={_VALUE}&b=2"
    assert _url_for_record(url) == url
    assert redact_secrets_in_text(url) == url


def test_the_first_parameter_of_an_encoded_form_body_is_masked() -> None:
    body = f"user%5Bpassword%5D={_VALUE}&user%5Bname%5D=someone"
    assert redact_secrets_in_text(body) == f"user%5Bpassword%5D={_MARK}&user%5Bname%5D=someone"
    code = f"environ[token]={_VALUE}"  # an assignment, not a parameter
    assert redact_secrets_in_text(code) == code


@pytest.mark.parametrize("name", NESTED_CREDENTIAL_PARAMS)
def test_every_listed_name_is_masked_by_all_three(name: str) -> None:
    url = f"https://h.example/v1?user[{name}]={_VALUE}"
    for masked in (_url_for_record(url), redact_secrets_in_text(url), redact_line(url)):
        assert _VALUE not in masked


def test_innermost_name() -> None:
    names = ["user[password]", "a[b][c]", "token[]", "token[0][]", "password", "[]", "a[b]c", ""]
    assert [innermost_name(n) for n in names] == ["password", "c", "token", "token", "", "", "", ""]


@pytest.mark.parametrize(
    "unit",
    ["[a]", "[0]", "[token]", "[token][0]", "%5Btoken%5D", "%5B0%5D", "%5B", "[", "?a[token]",
     "&amp;", "&token[0]", "%"],
)
def test_the_scan_is_linear(unit: str) -> None:
    text = "?" + unit * (200_000 // len(unit))
    started = time.perf_counter()
    assert redact_secrets_in_text(text) == text
    assert time.perf_counter() - started < 5.0


class _Echo(BaseHTTPRequestHandler):
    def log_message(self, *args: Any) -> None:
        pass

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers.get("content-length") or 0))
        reply = json.dumps({"echo": body.decode()}).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(reply)))
        self.end_headers()
        self.wfile.write(reply)


@pytest.fixture
def server() -> Iterator[str]:
    running = ThreadingHTTPServer(("127.0.0.1", 0), _Echo)
    threading.Thread(target=running.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{running.server_address[1]}"
    running.shutdown()
    running.server_close()


def _post(client: str, url: str, body: bytes) -> None:
    headers = {"content-type": "application/x-www-form-urlencoded"}
    if client == "requests":
        import requests

        requests.post(url, data=body, headers=headers)
    elif client == "httpx":
        import httpx

        httpx.post(url, content=body, headers=headers)
    elif client == "urllib3":
        import urllib3

        urllib3.PoolManager().request("POST", url, body=body, headers=headers)
    else:
        aiohttp = pytest.importorskip("aiohttp")

        async def send() -> None:
            async with aiohttp.ClientSession() as session:
                async with session.post(url, data=body, headers=headers) as reply:
                    await reply.read()

        asyncio.run(send())


_HOOKS: dict[str, Any] = {
    "requests": RequestsHook, "httpx": HttpxHook, "urllib3": Urllib3Hook, "aiohttp": AiohttpHook,
}


@pytest.mark.parametrize("client", sorted(_HOOKS))
@pytest.mark.parametrize("name", ["user[password]", "user%5Bpassword%5D", "auth[token]"])
def test_a_capsule_does_not_hold_the_value(
    tmp_path: Path, server: str, monkeypatch: pytest.MonkeyPatch, client: str, name: str
) -> None:
    registry = tmp_path / "registry.yaml"
    registry.write_text("patterns:\n- match: 127.0.0.1\n  gen_ai_system: openai\n")
    monkeypatch.setenv("NOVAFABRIC_URL_REGISTRY", str(registry))
    writer = CapsuleWriter(run_id=_RUN_ID, base_dir=tmp_path)
    writer.open()
    hook = _HOOKS[client](writer=writer, parent_span_id="aabbccddeeff0011")
    hook.install()
    try:
        url = f"{server}/v1/chat/completions?page[size]=5&{name}={_VALUE}"
        # The echo puts the form body into the recorded response.
        _post(client, url, f"user%5Bpassword%5D={_VALUE}&a=1&{name}={_VALUE}".encode())
    finally:
        hook.uninstall()
    capsule = tmp_path / _RUN_ID
    SecretScannerV0(capsule_dir=capsule, run_id=_RUN_ID).scan_and_redact()
    (line,) = (capsule / "model-calls.jsonl").read_text().splitlines()
    assert "page" in json.loads(line)["endpoint"] and _MARK in json.loads(line)["endpoint"]
    for path in capsule.rglob("*"):
        assert not path.is_file() or _VALUE.encode() not in path.read_bytes(), path.name
