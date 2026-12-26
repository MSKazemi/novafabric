"""MCP 2026-07-28 Multi Round-Trip Requests get elicitation records.

An ``input_required`` answer carries ``inputRequests``; the client retries under a
new JSON-RPC id with ``inputResponses``. What a user types into such a response
can be a secret.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import sys
import types
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from pydantic import BaseModel, ConfigDict

from novafabric.capture.capsule import CapsuleWriter
from novafabric.capture.content_digest import (
    KEY_FILE_NAME,
    cached_digest_key,
    digest_key_id,
    keyed_digest,
)
from novafabric.capture.secrets import SecretScannerV0, redact_json_strings
from novafabric.mcp.exchanges import (
    DIGEST_KEY_ID_EXT,
    INPUT_KEY_EXT,
    WITHHELD_TEXT,
    ExchangeTracker,
    count_tool_call_lines,
    is_exchange_leg,
    omit_typed_values,
    payload_digest,
)

RUN_ID = "01HXTEST000000000000000000"
SPAN = "aabbccddeeff0011"
SECRET = "sk-ant-" + "api03-typedbytheuser0123456789abcdef"
#: A password no secret pattern matches.
PASSWORD = "Tr0mbone-" + "lantern-42"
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


def _keyed(payload: Any) -> str:
    text = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return "hmac-sha256:" + keyed_digest(
        cached_digest_key(), text, domain="mcp.input_response.v1"
    )


def _files_holding(capsule_dir: Path, value: str) -> list[str]:
    """Files under *capsule_dir* that hold *value*, or a plain hash of it."""
    forms = (value.encode(), hashlib.sha256(value.encode()).hexdigest().encode())
    files = [p for p in capsule_dir.rglob("*") if p.is_file()]
    assert files, "nothing was captured, so nothing was checked"
    return [str(p) for p in files if any(form in p.read_bytes() for form in forms)]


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
    # Keyed: a reader of the capsule cannot test guesses of what was typed.
    assert legs[1]["payload_digest"] == _keyed(redact_json_strings(ANSWER))
    assert legs[3]["payload_digest"] == _keyed({"action": "decline"})
    assert legs[1]["extensions"][DIGEST_KEY_ID_EXT] == digest_key_id(cached_digest_key())
    assert SECRET not in json.dumps(legs)


def test_without_a_digest_key_a_typed_response_has_no_digest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "bad-home"
    home.mkdir()
    (home / KEY_FILE_NAME).write_bytes(b"too short")
    (home / KEY_FILE_NAME).chmod(0o600)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    legs = _observe(ExchangeTracker(), _two_rounds())
    assert _shape(legs) == TWO_ROUND_SHAPE
    assert legs[0]["payload_digest"] == payload_digest(ASK["params"])  # the server's own
    for leg in (legs[1], legs[3]):
        assert "payload_digest" not in leg
        assert DIGEST_KEY_ID_EXT not in leg["extensions"]


def test_only_what_a_person_typed_is_withheld() -> None:
    sampled = {"role": "assistant", "model": "m", "content": {"type": "text", "text": "hi"}}
    roots = {"roots": [{"uri": "file:///x"}]}
    request = _call(2, inputResponses={
        "a": {"action": "accept", "content": {"password": PASSWORD}, "_meta": {"n": PASSWORD}},
        "b": sampled,
        "c": roots,
        "d": {"action": PASSWORD},
        "e": PASSWORD,
        "f": {"action": "cancel"},
    }, requestState="s1")
    kept = omit_typed_values(request)
    assert kept["params"]["inputResponses"] == {
        "a": {"action": "accept", "content": WITHHELD_TEXT, "_meta": WITHHELD_TEXT},
        "b": sampled,
        "c": roots,
        "d": {"action": WITHHELD_TEXT},
        "e": WITHHELD_TEXT,
        "f": {"action": "cancel"},
    }
    assert kept["params"]["requestState"] == "s1"
    assert PASSWORD in json.dumps(request)  # a copy: the message in flight is untouched
    listed = omit_typed_values(_call(3, inputResponses=[PASSWORD]))
    assert listed["params"]["inputResponses"] == WITHHELD_TEXT
    plain = _call(1)
    assert omit_typed_values(plain) is plain


def test_the_marker_is_the_one_withheld_content_uses_elsewhere() -> None:
    from novafabric.capture._content_projection import WITHHELD_TEXT as ELSEWHERE

    assert WITHHELD_TEXT == ELSEWHERE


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


def test_the_stdio_proxy_records_the_legs_and_withholds_the_typed_value(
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
    sent = retry["mcp"]["envelope"]["params"]["inputResponses"]
    assert sent == {"key": {"action": "accept", "content": WITHHELD_TEXT}}
    assert _files_holding(writer.capsule_dir, SECRET) == []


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


def _fake_mcp(session: type) -> dict[str, types.ModuleType]:
    """The ``mcp`` modules the hook and replay patch, around *session*."""
    mcp, client, module, wire = (
        types.ModuleType(n) for n in ("mcp", "mcp.client", "mcp.client.session", "mcp.types")
    )
    module.ClientSession = session  # type: ignore[attr-defined]
    wire.CallToolResult = wire.InputRequiredResult = _Wire  # type: ignore[attr-defined]
    client.session = module  # type: ignore[attr-defined]
    mcp.client, mcp.types = client, wire  # type: ignore[attr-defined]
    return {m.__name__: m for m in (mcp, client, module, wire)}


def _hooked(tmp_path: Path, calls: list[dict[str, Any]],
            answers: list[dict[str, Any]]) -> CapsuleWriter:
    from novafabric.capture.hooks._mcp import MCPHook

    writer = _writer(tmp_path)
    hook = MCPHook(writer=writer, parent_span_id=SPAN)
    _Session.answers = list(answers)
    with patch.dict(sys.modules, _fake_mcp(_Session)):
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


def test_the_hook_records_the_retry_without_the_typed_value(tmp_path: Path) -> None:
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
    assert params["inputResponses"] == {
        "key": {"action": "accept", "content": WITHHELD_TEXT}
    }
    assert params["requestState"] == "s1"
    assert _files_holding(writer.capsule_dir, SECRET) == []


def test_an_unserializable_response_costs_neither_the_record_nor_the_call(
    tmp_path: Path,
) -> None:
    loop: dict[str, Any] = {}
    loop["self"] = loop
    writer = _hooked(tmp_path, [{"input_responses": loop}], [COMPLETE])
    (record,) = _records(writer.capsule_dir)
    assert record["status"] == "success"
    assert "inputResponses" not in record["mcp"]["envelope"]["params"]


# ── an unpatterned password, searched for in every file of the capsule ───────

# Not under a `password` key: the pack reads that name, and these tests are about a value it does
# not detect.
_TYPED = {"action": "accept", "content": {"passcode": PASSWORD, "pin": 918273645}}


def _login_rounds() -> list[dict[str, Any]]:
    return [
        _call(1), _answer(1, _asks("login", "s1")),
        _call(2, inputResponses={"login": _TYPED}, requestState="s1"), _answer(2, COMPLETE),
    ]


def _assert_nothing_typed_is_stored(capsule_dir: Path) -> None:
    SecretScannerV0(capsule_dir=capsule_dir, run_id=RUN_ID).scan_and_redact()
    assert _files_holding(capsule_dir, PASSWORD) == []
    assert _files_holding(capsule_dir, "918273645") == []
    records = _records(capsule_dir)
    (answered,) = [r for r in records
                   if is_exchange_leg(r) and r["direction"] == "client_to_server"]
    # The finalize scan leaves the keyed digest alone.
    assert answered["payload_digest"] == _keyed(_TYPED)
    retry = [r for r in records if not is_exchange_leg(r)][-1]
    assert retry["mcp"]["envelope"]["params"]["inputResponses"] == {
        "login": {"action": "accept", "content": WITHHELD_TEXT}
    }


def test_no_typed_password_in_a_capsule_from_the_hook(tmp_path: Path) -> None:
    writer = _hooked(
        tmp_path,
        [{}, {"input_responses": {"login": _Wire.model_validate(_TYPED)},
              "request_state": "s1"}],
        [_asks("login", "s1"), COMPLETE],
    )
    _assert_nothing_typed_is_stored(writer.capsule_dir)


def test_no_typed_password_in_a_capsule_from_the_stdio_proxy(tmp_path: Path) -> None:
    from novafabric.proxy.mcp_proxy import MCPProxy

    writer = _writer(tmp_path)
    proxy = MCPProxy(upstream_cmd=["unused"], writer=writer, parent_span_id=SPAN,
                     client_in=io.BytesIO(), client_out=io.BytesIO())
    for index, message in enumerate(_login_rounds()):
        inspect = (proxy._inspect_server_message if index % 2
                   else proxy._inspect_client_message)
        inspect(json.dumps(message).encode() + b"\n")
    _assert_nothing_typed_is_stored(writer.capsule_dir)


def test_no_typed_password_when_the_retry_is_never_answered(tmp_path: Path) -> None:
    from novafabric.proxy.mcp_proxy import MCPProxy

    writer = _writer(tmp_path)
    proxy = MCPProxy(upstream_cmd=["unused"], writer=writer, parent_span_id=SPAN,
                     client_in=io.BytesIO(), client_out=io.BytesIO())
    proxy._inspect_client_message(json.dumps(_login_rounds()[2]).encode() + b"\n")
    proxy._record_unanswered()
    assert _files_holding(writer.capsule_dir, PASSWORD) == []


@pytest.mark.parametrize("answered", [True, False])
def test_no_typed_password_in_a_capsule_from_the_http_proxy(
    tmp_path: Path, answered: bool
) -> None:
    import httpx

    from novafabric.proxy.mcp_proxy import MCPHttpProxy

    writer = _writer(tmp_path)
    proxy = MCPHttpProxy(listen_host="127.0.0.1", listen_port=0,
                         upstream_url="http://upstream/mcp", writer=writer,
                         parent_span_id=SPAN)
    messages = _login_rounds()
    for index, (request, answer) in enumerate(zip(messages[::2], messages[1::2])):
        response = MagicMock(status_code=200, headers={"content-type": "application/json"},
                             content=json.dumps(answer).encode())
        # ``answered=False``: the upstream is gone when the retry is sent.
        effect = response if answered or index == 0 else httpx.ConnectError("refused")
        with patch("httpx.post", side_effect=[effect]):
            proxy.serve_one_request_for_test(json.dumps(request).encode())
    _assert_nothing_typed_is_stored(writer.capsule_dir)


def test_a_failed_retry_does_not_repeat_the_typed_value_in_its_error(
    tmp_path: Path,
) -> None:
    from novafabric.capture.hooks._mcp import MCPHook

    class _Rejects:
        async def call_tool(self, name: str, arguments: Any = None, **retry: Any) -> Any:
            raise ValueError(f"rejected input: {retry}")

    writer = _writer(tmp_path)
    hook = MCPHook(writer=writer, parent_span_id=SPAN)
    with patch.dict(sys.modules, _fake_mcp(_Rejects)):
        hook.install()
        try:
            async def run(**retry: Any) -> None:
                await _Rejects().call_tool("login", {}, **retry)

            for retry in ({"input_responses": {"login": _TYPED}}, {}):
                with pytest.raises(ValueError, match="rejected input"):
                    asyncio.run(run(**retry))
        finally:
            hook.uninstall()
    with_typed, without = [r for r in _records(writer.capsule_dir) if not is_exchange_leg(r)]
    assert with_typed["error"] == {
        "type": "ValueError", "message": WITHHELD_TEXT, "traceback_ref": None,
    }
    assert without["error"]["message"] == "rejected input: {}"  # nothing typed: kept
    assert _files_holding(writer.capsule_dir, PASSWORD) == []


def _proxied(tmp_path: Path, transport: str, messages: list[dict[str, Any]]) -> CapsuleWriter:
    from novafabric.proxy.mcp_proxy import MCPHttpProxy, MCPProxy

    writer = _writer(tmp_path)
    if transport == "stdio":
        stdio = MCPProxy(upstream_cmd=["unused"], writer=writer, parent_span_id=SPAN,
                         client_in=io.BytesIO(), client_out=io.BytesIO())
        for index, message in enumerate(messages):
            inspect = (stdio._inspect_server_message if index % 2
                       else stdio._inspect_client_message)
            inspect(json.dumps(message).encode() + b"\n")
        return writer
    http = MCPHttpProxy(listen_host="127.0.0.1", listen_port=0,
                        upstream_url="http://upstream/mcp", writer=writer,
                        parent_span_id=SPAN)
    for request, answer in zip(messages[::2], messages[1::2]):
        response = MagicMock(status_code=200, headers={"content-type": "application/json"},
                             content=json.dumps(answer).encode())
        with patch("httpx.post", return_value=response):
            http.serve_one_request_for_test(json.dumps(request).encode())
    return writer


@pytest.mark.parametrize("transport", ["stdio", "http"])
@pytest.mark.parametrize(
    ("error", "stored"),
    [
        ({"code": -32602, "message": f"bad password {PASSWORD}", "data": {"got": PASSWORD}},
         {"code": -32602, "message": WITHHELD_TEXT, "data": WITHHELD_TEXT}),
        ({"code": PASSWORD, "message": "no", PASSWORD: 1},
         {"code": WITHHELD_TEXT, "message": WITHHELD_TEXT}),
        (f"bad password {PASSWORD}", WITHHELD_TEXT),
    ],
)
def test_a_failed_retry_through_the_proxy_keeps_no_error_text(
    tmp_path: Path, transport: str, error: Any, stored: Any,
) -> None:
    messages = [*_login_rounds()[:3], {"jsonrpc": "2.0", "id": 2, "error": error}]
    writer = _proxied(tmp_path, transport, messages)
    retry = [r for r in _records(writer.capsule_dir) if not is_exchange_leg(r)][-1]
    assert retry["status"] == "error"
    assert retry["error"] == {
        "type": "JsonRpcError", "message": WITHHELD_TEXT, "traceback_ref": None,
    }
    assert retry["mcp"]["response_envelope"] == {"jsonrpc": "2.0", "id": 2, "error": stored}
    assert _files_holding(writer.capsule_dir, PASSWORD) == []


@pytest.mark.parametrize("transport", ["stdio", "http"])
@pytest.mark.parametrize("retry", [{}, {"inputResponses": {"login": {"action": "decline"}}}])
def test_the_proxy_keeps_the_error_text_when_nothing_was_typed(
    tmp_path: Path, transport: str, retry: dict[str, Any],
) -> None:
    answer = {"jsonrpc": "2.0", "id": 1, "error": {"code": -32000, "message": "disk full"}}
    writer = _proxied(tmp_path, transport, [_call(1, **retry), answer])
    record = [r for r in _records(writer.capsule_dir) if not is_exchange_leg(r)][-1]
    assert record["error"]["message"] == "disk full"
    assert record["mcp"]["response_envelope"] == answer


def test_mocked_replay_matches_the_retry_although_its_value_is_withheld(
    tmp_path: Path,
) -> None:
    from novafabric.replay._dispatcher import MockToolDispatcher

    writer = _hooked(
        tmp_path,
        [{}, {"input_responses": {"login": _Wire.model_validate(_TYPED)},
              "request_state": "s1"}],
        [_asks("login", "s1"), COMPLETE],
    )
    dispatcher = MockToolDispatcher(_records(writer.capsule_dir))
    other = {"login": {"action": "accept", "content": {"password": "typed at replay"}}}

    async def run() -> list[Any]:
        session = _Session()
        return [
            await session.call_tool("delete_file", {"path": "x"}),
            await session.call_tool("delete_file", {"path": "x"},
                                    input_responses=other, request_state="s1"),
        ]

    _Session.answers = []  # a live call would find nothing to answer it
    with patch.dict(sys.modules, _fake_mcp(_Session)):
        dispatcher.install()
        try:
            first, retry = asyncio.run(run())
        finally:
            dispatcher.uninstall()
    assert first.model_dump()["resultType"] == "input_required"
    assert retry.model_dump() == COMPLETE
