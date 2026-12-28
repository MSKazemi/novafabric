"""The exchange records of ``tool-calls.jsonl`` satisfy the ``tool-call`` schema.

An ``elicitation/create``, ``sampling/createMessage`` or ``roots/list`` exchange is
recorded beside the tool calls as a record of its own (``kind: mcp``, no
``tool_name``). The schema used to require every tool-call field of it and to
reject its own fields, so no schema-checking reader could load such a capsule.
The schema now admits that one shape; every other record is validated as before.
"""

from __future__ import annotations

import copy
import io
import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import jsonschema
import pytest

from novafabric.capture._content_policy import resolve_run_content_policy
from novafabric.capture.capsule import CapsuleWriter
from novafabric.capture.content_digest import load_or_create_digest_key
from novafabric.mcp.exchanges import (
    INPUT_REQUIRED,
    INPUT_RESPONSES,
    TASKS_EXTENSION_KEY,
    ExchangeTracker,
    is_exchange_leg,
)

REPO = Path(__file__).resolve().parents[1]
#: The in-force copies (same ``$id``); ``schemas/`` is the OAS v1.0 target, whose
#: records are ``schema_version: 1.x``.
_COPIES = (
    REPO / "src" / "novafabric" / "schemas",
    REPO / "ui" / "dashboard" / "src" / "data" / "schemas",
)
RUN_ID = "01HXTEST000000000000000000"
SPAN = "aabbccddeeff0011"
UP, DOWN = "client_to_server", "server_to_client"


def _errors(record: dict[str, Any]) -> list[str]:
    found = []
    for directory in _COPIES:
        schema = json.loads((directory / "tool-call.schema.json").read_text())
        validator = jsonschema.Draft202012Validator(
            schema, format_checker=jsonschema.FormatChecker()
        )
        found += [f"{directory.parent.name}: {e.message}" for e in validator.iter_errors(record)]
    return found


def _call(rpc_id: int, **retry: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": rpc_id, "method": "tools/call",
            "params": {"name": "login", "arguments": {}, **retry}}


def _answer(rpc_id: int, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": rpc_id, "result": result}


def _messages() -> list[tuple[dict[str, Any], str]]:
    """One call that asks for all three kinds of input, and its completed retry."""
    asks = {
        "resultType": "input_required",
        "requestState": "s1",
        "extensions": {TASKS_EXTENSION_KEY: {"taskId": "t-1"}},
        "inputRequests": {
            "key": {"method": "elicitation/create", "params": {"message": "Which key?"}},
            "model": {"method": "sampling/createMessage", "params": {"messages": []}},
            "dirs": {"method": "roots/list", "params": {}},
        },
    }
    responses = {
        "key": {"action": "accept", "content": {"code": "1234"}},
        "model": {"model": "m", "role": "assistant", "content": {"type": "text", "text": "ok"}},
        "dirs": {"roots": []},
    }
    return [
        (_call(1), UP),
        (_answer(1, asks), DOWN),
        (_call(2, inputResponses=responses, requestState="s1"), UP),
        (_answer(2, {"resultType": "complete", "content": []}), DOWN),
    ]


def _legs() -> list[dict[str, Any]]:
    tracker = ExchangeTracker()
    return [
        r
        for message, direction in _messages()
        for r in tracker.observe_all(message, direction=direction, protocol_version="2026-07-28")
    ]


def _writer(tmp_path: Path, level: str | None = None) -> CapsuleWriter:
    policy = None
    if level is not None:
        load_or_create_digest_key(tmp_path / "keys")
        policy = resolve_run_content_policy(preview=True, level=level, key_dir=tmp_path / "keys")
        assert policy.has_key
    writer = CapsuleWriter(run_id=RUN_ID, base_dir=tmp_path, content_policy=policy)
    writer.open()
    return writer


def _records(writer: CapsuleWriter) -> list[dict[str, Any]]:
    text = (writer.capsule_dir / "tool-calls.jsonl").read_text()
    return [json.loads(line) for line in text.splitlines() if line.strip()]


@pytest.mark.parametrize("level", [None, "metadata", "standard", "forensic"])
def test_exchange_records_validate_at_every_content_level(
    tmp_path: Path, level: str | None
) -> None:
    writer = _writer(tmp_path, level)
    for leg in _legs():
        writer.append_tool_call(leg)

    written = _records(writer)
    assert len(written) == 6
    assert all(is_exchange_leg(r) for r in written)
    assert [_errors(r) for r in written] == [[]] * 6


def test_a_record_without_a_digest_key_still_validates() -> None:
    """A typed response has no ``payload_digest`` when no key can be used."""
    with patch("novafabric.mcp.exchanges.cached_digest_key", side_effect=OSError("no key")):
        legs = _legs()
    assert any("payload_digest" not in r for r in legs)
    assert [_errors(r) for r in legs] == [[]] * len(legs)


def test_the_draft_method_records_validate() -> None:
    tracker = ExchangeTracker()
    legs = [
        tracker.observe({"id": 7, "method": method, "params": {}}, direction=direction)
        for method, direction in ((INPUT_REQUIRED, DOWN), (INPUT_RESPONSES, UP))
    ]
    assert [_errors(r) for r in legs if r is not None] == [[], []]


@pytest.mark.parametrize("transport", ["stdio", "http"])
def test_every_record_the_proxy_writes_for_an_exchange_validates(
    tmp_path: Path, transport: str
) -> None:
    from novafabric.proxy.mcp_proxy import MCPHttpProxy, MCPProxy

    writer = _writer(tmp_path)
    messages = [message for message, _ in _messages()]
    if transport == "stdio":
        stdio = MCPProxy(upstream_cmd=["unused"], writer=writer, parent_span_id=SPAN,
                         client_in=io.BytesIO(), client_out=io.BytesIO())
        for index, message in enumerate(messages):
            inspect = (stdio._inspect_server_message if index % 2
                       else stdio._inspect_client_message)
            inspect(json.dumps(message).encode() + b"\n")
    else:
        http = MCPHttpProxy(listen_host="127.0.0.1", listen_port=0,
                            upstream_url="http://upstream/mcp", writer=writer,
                            parent_span_id=SPAN)
        for request, answer in zip(messages[::2], messages[1::2]):
            response = MagicMock(status_code=200,
                                 headers={"content-type": "application/json"},
                                 content=json.dumps(answer).encode())
            with patch("httpx.post", return_value=response):
                http.serve_one_request_for_test(json.dumps(request).encode())

    written = _records(writer)
    assert sum(map(is_exchange_leg, written)) == 6
    assert [_errors(r) for r in written] == [[]] * len(written)


@pytest.mark.parametrize(
    "field", ["mcp_method", "round", "direction", "mutates", "tool_call_id"]
)
def test_an_exchange_record_needs_its_own_fields(field: str) -> None:
    record = copy.deepcopy(_legs()[0])
    del record[field]
    assert _errors(record)


@pytest.mark.parametrize(
    "change",
    [
        {"direction": "sideways"},
        {"round": 0},
        {"payload_digest": "not-a-digest"},
        {"surprise": 1},
        # Only a record that is not a tool call is exempt from the tool-call fields.
        {"tool_name": "login", "schema_version": "0.1.0"},
    ],
)
def test_a_malformed_exchange_record_is_rejected(change: dict[str, Any]) -> None:
    assert _errors({**_legs()[0], **change})


def test_a_record_that_only_says_kind_mcp_is_not_exempt() -> None:
    record = {k: v for k, v in _legs()[0].items() if k != "mcp_exchange_id"}
    assert _errors(record)
