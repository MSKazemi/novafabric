"""The harness's loopback servers never let request text start a new response header."""

from __future__ import annotations

import http.client
import json
from collections.abc import Iterator

import pytest

from replay.fidelity._harness import FakeBedrock


@pytest.fixture
def bedrock() -> Iterator[FakeBedrock]:
    server = FakeBedrock()
    yield server
    server.close()


def _post(port: int, path: str, prompt: str) -> http.client.HTTPResponse:
    body = json.dumps({"messages": [{"role": "user", "content": [{"text": prompt}]}]})
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        conn.request("POST", path, body=body.encode())
        response = conn.getresponse()
        response.read()
        return response
    finally:
        conn.close()


@pytest.mark.parametrize("route", ["converse", "converse-stream"])
@pytest.mark.parametrize("break_", ["\r\n", "\n", "\r"], ids=["crlf", "lf", "cr"])
def test_a_line_break_in_the_prompt_adds_no_header(
    bedrock: FakeBedrock, route: str, break_: str
) -> None:
    response = _post(bedrock.port, f"/model/m/{route}", f"q2{break_}x-injected: 1")
    assert response.getheader("x-injected") is None
    assert response.getheader("x-amzn-requestid") == "req-q2x-injected: 1"


@pytest.mark.parametrize("route", ["converse", "converse-stream"])
def test_a_plain_prompt_is_echoed_unchanged(bedrock: FakeBedrock, route: str) -> None:
    response = _post(bedrock.port, f"/model/m/{route}", "q1")
    assert response.getheader("x-amzn-requestid") == "req-q1"
