"""MCP 2026-07-28 Multi Round-Trip Requests get elicitation records.

An ``input_required`` answer carries ``inputRequests``; the client retries under a
new JSON-RPC id with ``inputResponses``. What a user types into such a response
can be a secret.
"""

from __future__ import annotations

import asyncio
import io
import json
import sys
import types
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

from pydantic import BaseModel, ConfigDict

from novafabric.capture.capsule import CapsuleWriter
from novafabric.capture.secrets import SecretScannerV0, redact_json_strings
from novafabric.mcp.exchanges import (
    INPUT_KEY_EXT,
    ExchangeTracker,
    count_tool_call_lines,
    is_exchange_leg,
    payload_digest,
)

RUN_ID = "01HXTEST000000000000000000"
SPAN = "aabbccddeeff0011"
SECRET = "sk-ant-" + "api03-typedbytheuser0123456789abcdef"
ANSWER = {"action": "accept", "content": {"api_key": SECRET}}
ASK = {"method": "elicitation/create",
       "params": {"mode": "form", "message": "Which key?",
                  "requestedSchema": {"type": "object"}}}
COMPLETE: dict[str, Any] = {
    "resultType": "complete", "content": [{"type": "text", "text": "done"}],
}


def _asks(key: str, state: str | None) -> dict[str, Any]:
    result: dict[str, Any] = {"resultType": "input_required", "inputRequests": {key: ASK}}
    if state is not None:
        result["requestState"] = state
    return result


def _call(rpc_id: int, *, path: str = "x", **retry: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": rpc_id, "method": "tools/call",
            "params": {"name": "delete_file", "arguments": {"path": path}, **retry}}


def _answer(rpc_id: int, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": rpc_id, "result": result}


def _two_rounds() -> list[tuple[dict[str, Any], str]]:
    up, down = "client_to_server", "server_to_client"
    return [
        (_call(1), up),
        (_answer(1, _asks("key", "s1")), down),
        (_call(2, inputResponses={"key": ANSWER}, requestState="s1"), up),
        (_answer(2, _asks("confirm", "s2")), down),
        (_call(3, inputResponses={"confirm": {"action": "decline"}}, requestState="s2"), up),
        (_answer(3, COMPLETE), down),
    ]


def _observe(
    tracker: ExchangeTracker, messages: list[tuple[dict[str, Any], str]]
) -> list[dict[str, Any]]:
    return [r for m, d in messages for r in tracker.observe_all(m, direction=d)]


def _writer(tmp_path: Path) -> CapsuleWriter:
    writer = CapsuleWriter(run_id=RUN_ID, base_dir=tmp_path)
    writer.open()
    return writer


def _records(capsule_dir: Path) -> list[dict[str, Any]]:
    text = (capsule_dir / "tool-calls.jsonl").read_text()
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def _shape(legs: list[dict[str, Any]]) -> list[tuple[str, str, int, str]]:
    return [(r["mcp_method"], r["direction"], r["round"], r["extensions"][INPUT_KEY_EXT])
            for r in legs]


TWO_ROUND_SHAPE = [
    ("elicitation/create", "server_to_client", 1, "key"),
    ("elicitation/create", "client_to_server", 1, "key"),
    ("elicitation/create", "server_to_client", 2, "confirm"),
    ("elicitation/create", "client_to_server", 2, "confirm"),
]


def test_two_rounds_share_one_exchange_across_new_request_ids() -> None:
    legs = _observe(ExchangeTracker(), _two_rounds())
    assert _shape(legs) == TWO_ROUND_SHAPE
    assert len({r["mcp_exchange_id"] for r in legs}) == 1
    assert all(r["mutates"] is False and r["kind"] == "mcp" for r in legs)
    assert legs[0]["payload_digest"] == payload_digest(ASK["params"])
    # Over the redacted answer: the digest cannot confirm a guess of the secret.
    assert legs[1]["payload_digest"] == payload_digest(redact_json_strings(ANSWER))
    assert SECRET not in json.dumps(legs)


def test_ordinary_calls_and_unseen_requests_give_no_record() -> None:
    tracker = ExchangeTracker()
    assert _observe(tracker, [(_call(1), "client_to_server"),
                              (_answer(1, COMPLETE), "server_to_client")]) == []
    # An answer whose request was never seen cannot be told from anything else.
    assert tracker.observe_all(_answer(9, _asks("key", "s1")),
                               direction="server_to_client") == []
    # The server's own requests number their ids separately.
    assert _observe(tracker, [(_call(2), "client_to_server")]) == []
    server_request = {"jsonrpc": "2.0", "id": 2, "method": "ping"}
    assert tracker.observe_all(server_request, direction="server_to_client") == []


def test_a_retry_that_matches_no_single_answer_is_not_spliced() -> None:
    up, down = "client_to_server", "server_to_client"
    tracker = ExchangeTracker()
    asked = _observe(tracker, [
        (_call(1), up), (_call(2), up),  # identical calls, and the server sends no state
        (_answer(1, _asks("key", None)), down), (_answer(2, _asks("key", None)), down),
    ])
    (ambiguous,) = _observe(tracker, [(_call(3, inputResponses={"key": ANSWER}), up)])
    assert ambiguous["mcp_exchange_id"] not in {r["mcp_exchange_id"] for r in asked}
    assert ambiguous["mcp_method"] == "elicitation/create"  # read from the answer itself

    (other,) = _observe(tracker, [(_call(4, path="y"), up),
                                  (_answer(4, _asks("key", "s")), down)])
    (forged,) = _observe(tracker, [(_call(5, path="y", inputResponses={"key": ANSWER},
                                          requestState="not-s"), up)])
    assert forged["mcp_exchange_id"] != other["mcp_exchange_id"]


def test_sampling_and_roots_requests_keep_their_own_method() -> None:
    result = {"resultType": "input_required", "inputRequests": {
        "a": {"method": "sampling/createMessage", "params": {}},
        "b": {"method": "roots/list"},
        "c": {"method": "tools/call", "params": {}},  # not something a server may ask
    }}
    request = {"jsonrpc": "2.0", "id": 1, "method": "resources/read",
               "params": {"uri": "file:///x"}}
    legs = _observe(ExchangeTracker(), [(request, "client_to_server"),
                                        (_answer(1, result), "server_to_client")])
    assert [r["mcp_method"] for r in legs] == ["sampling/createMessage", "roots/list"]


def test_exchange_records_are_not_counted_as_tool_calls() -> None:
    from novafabric.replay._fidelity import not_interceptable_tool_count
    from novafabric.replay._replayability_summary import assess

    legs = _observe(ExchangeTracker(), _two_rounds())
    assert all(is_exchange_leg(r) for r in legs)
    call = {"tool_name": "t", "transport": "shell"}
    lines = [json.dumps(r) for r in [*legs, call]] + ["", '{"mcp_exchange_id": torn']
    assert count_tool_call_lines(lines) == 2  # the call and the unreadable line
    assert not_interceptable_tool_count([*legs, call]) == 1
    assert assess({}, [], legs) == assess({}, [], [])


def test_the_stdio_proxy_records_the_legs_and_redacts_the_typed_secret(
    tmp_path: Path,
) -> None:
    from novafabric.cli._proxy_capsule import proxy_writer
    from novafabric.proxy.mcp_proxy import MCPProxy

    writer = proxy_writer(tmp_path / RUN_ID)  # no capture child: redacts on append
    writer.open()
    proxy = MCPProxy(upstream_cmd=["unused"], writer=writer, parent_span_id=SPAN,
                     client_in=io.BytesIO(), client_out=io.BytesIO())
    for message, direction in _two_rounds():
        inspect = (proxy._inspect_client_message if direction == "client_to_server"
                   else proxy._inspect_server_message)
        inspect(json.dumps(message).encode() + b"\n")

    records = _records(writer.capsule_dir)
    assert _shape([r for r in records if is_exchange_leg(r)]) == TWO_ROUND_SHAPE
    retry = next(r for r in records if not is_exchange_leg(r)
                 and r["mcp"]["request_id"] == "2")
    sent = retry["mcp"]["envelope"]["params"]["inputResponses"]["key"]
    assert sent["content"]["api_key"] == "[REDACTED:anthropic-api-key]"
    assert not [p for p in writer.capsule_dir.rglob("*")
                if p.is_file() and SECRET in p.read_text(errors="ignore")]


def test_the_http_proxy_records_the_legs(tmp_path: Path) -> None:
    from novafabric.proxy.mcp_proxy import MCPHttpProxy

    writer = _writer(tmp_path)
    proxy = MCPHttpProxy(listen_host="127.0.0.1", listen_port=0,
                         upstream_url="http://upstream/mcp", writer=writer,
                         parent_span_id=SPAN)
    messages = [m for m, _ in _two_rounds()]
    for request, answer in zip(messages[::2], messages[1::2]):
        response = MagicMock(status_code=200, headers={"content-type": "application/json"},
                             content=json.dumps(answer).encode())
        with patch("httpx.post", return_value=response):
            proxy.serve_one_request_for_test(json.dumps(request).encode())
    records = _records(writer.capsule_dir)
    assert _shape([r for r in records if is_exchange_leg(r)]) == TWO_ROUND_SHAPE
    assert len([r for r in records if not is_exchange_leg(r)]) == 3


class _Wire(BaseModel):
    """Stands in for an SDK model: dumps to what travelled on the wire."""

    model_config = ConfigDict(extra="allow")


class _Session:
    """``ClientSession`` with the retry keywords of the 2026-07-28 SDK."""

    answers: list[dict[str, Any]] = []

    async def call_tool(
        self, name: str, arguments: dict[str, Any] | None = None, *,
        input_responses: Any = None, request_state: str | None = None,
    ) -> _Wire:
        return _Wire.model_validate(type(self).answers.pop(0))


def _hooked(tmp_path: Path, calls: list[dict[str, Any]],
            answers: list[dict[str, Any]]) -> CapsuleWriter:
    from novafabric.capture.hooks._mcp import MCPHook

    session_mod = types.ModuleType("mcp.client.session")
    session_mod.ClientSession = _Session  # type: ignore[attr-defined]
    client_mod = types.ModuleType("mcp.client")
    client_mod.session = session_mod  # type: ignore[attr-defined]
    mcp = types.ModuleType("mcp")
    mcp.client = client_mod  # type: ignore[attr-defined]
    fake = {"mcp": mcp, "mcp.client": client_mod, "mcp.client.session": session_mod}
    writer = _writer(tmp_path)
    hook = MCPHook(writer=writer, parent_span_id=SPAN)
    _Session.answers = list(answers)
    with patch.dict(sys.modules, fake):
        hook.install()
        try:
            async def run() -> None:
                for retry in calls:
                    await _Session().call_tool("delete_file", {"path": "x"}, **retry)

            asyncio.run(run())
        finally:
            hook.uninstall()
    assert hook.dropped_records == 0
    return writer


def test_the_hook_records_the_retry_as_sent_and_finalize_redacts_it(tmp_path: Path) -> None:
    writer = _hooked(
        tmp_path,
        [{}, {"input_responses": {"key": _Wire.model_validate(ANSWER)},
              "request_state": "s1"}],
        [_asks("key", "s1"), COMPLETE],
    )
    records = _records(writer.capsule_dir)
    legs = [r for r in records if is_exchange_leg(r)]
    assert _shape(legs) == TWO_ROUND_SHAPE[:2]
    assert len({r["mcp_exchange_id"] for r in legs}) == 1
    first, retry = [r for r in records if not is_exchange_leg(r)]
    assert set(first["mcp"]["envelope"]["params"]) == {"name", "arguments"}
    params = retry["mcp"]["envelope"]["params"]
    assert params["inputResponses"] == {"key": ANSWER}
    assert params["requestState"] == "s1"

    SecretScannerV0(capsule_dir=writer.capsule_dir, run_id=RUN_ID).scan_and_redact()
    stored = (writer.capsule_dir / "tool-calls.jsonl").read_text()
    assert SECRET not in stored
    assert "[REDACTED:anthropic-api-key]" in stored


def test_an_unserializable_response_costs_neither_the_record_nor_the_call(
    tmp_path: Path,
) -> None:
    loop: dict[str, Any] = {}
    loop["self"] = loop
    writer = _hooked(tmp_path, [{"input_responses": loop}], [COMPLETE])
    (record,) = _records(writer.capsule_dir)
    assert record["status"] == "success"
    assert "inputResponses" not in record["mcp"]["envelope"]["params"]
