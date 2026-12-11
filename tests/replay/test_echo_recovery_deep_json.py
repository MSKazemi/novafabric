# Copyright 2024 NovaFabric Contributors
# SPDX-License-Identifier: Apache-2.0
"""A deeply nested JSON echo is not a reading, never a traceback.

``_echo_recovery._texts`` parsed an echo's text with ``json.loads`` and caught
``ValueError`` only. JSON nested deeper than the interpreter's recursion limit
raises ``RecursionError``, which escaped ``recover_tool_results_from_echo`` --
called by every mocked ``nova replay`` (``--dry-run`` included) before the mode
ran. A tool's output is untrusted data, so a capsule whose tool returned
``[[[[...]]]]`` could not be replayed or inspected.
"""

from __future__ import annotations

from typing import Any

from novafabric.capture import _tool_codec as codec
from novafabric.capture.hooks._python_tool import PAYLOADS_OFF_REASON
from novafabric.replay._echo_recovery import (
    ECHO_NO_MATCH,
    ECHO_RECOVERY_EXT,
    SOURCE_EXT,
    SOURCE_MODEL_REQUEST_ECHO,
    recover_tool_results_from_echo,
)

LC_ID = "io.novafabric.langchain_tool_call_id"
#: Far past any interpreter's JSON recursion limit.
DEPTH = 200_000


def _digest(value: Any) -> str:
    digest = codec.encode_result(value, keep_value=False).digest
    assert digest is not None
    return digest


def _tool_record(value: Any, call_id: str = "call_A") -> dict[str, Any]:
    return {
        "tool_call_id": f"rec-{call_id}", "tool_name": "fetch", "transport": "python",
        "mutation_class": "unknown", "arguments": {}, "result": None, "status": "success",
        "extensions": {
            "io.novafabric.tool_surface": "langchain.tool",
            LC_ID: call_id,
            "io.novafabric.arguments_digest": "abc",
            "io.novafabric.result_digest": _digest(value),
            "io.novafabric.result_codec": "not-servable",
            "io.novafabric.not_servable_reason": PAYLOADS_OFF_REASON,
            "io.novafabric.langchain_tool_seam": "observed",
        },
    }


def _chat_echo(call_id: str, content: str) -> dict[str, Any]:
    return {
        "model_call_id": f"m-{call_id}", "gen_ai.system": "openai",
        "gen_ai.request.messages": [
            {"role": "user", "content": "go"},
            {"role": "tool", "tool_call_id": call_id, "content": content},
        ],
    }


def test_deeply_nested_echo_is_not_recovered_and_does_not_raise() -> None:
    deep = "[" * DEPTH + "]" * DEPTH
    record = _tool_record({"rows": 1})
    out = recover_tool_results_from_echo([record], [_chat_echo("call_A", deep)])
    assert len(out) == 1
    ext = out[0]["extensions"]
    assert ext[ECHO_RECOVERY_EXT] == ECHO_NO_MATCH
    assert SOURCE_EXT not in ext
    assert out[0]["result"] is None


def test_deep_echo_in_one_record_does_not_stop_recovery_of_another() -> None:
    deep = "[" * DEPTH + "]" * DEPTH
    bad = _tool_record({"rows": 1}, "call_A")
    good = _tool_record({"ok": True}, "call_B")
    model = {
        "model_call_id": "m-1", "gen_ai.system": "openai",
        "gen_ai.request.messages": [
            {"role": "tool", "tool_call_id": "call_A", "content": deep},
            {"role": "tool", "tool_call_id": "call_B", "content": '{"ok": true}'},
        ],
    }
    out = recover_tool_results_from_echo([bad, good], [model])
    assert out[0]["extensions"][ECHO_RECOVERY_EXT] == ECHO_NO_MATCH
    assert out[1]["extensions"].get(SOURCE_EXT) == SOURCE_MODEL_REQUEST_ECHO
    assert out[1]["result"] == {"value": {"ok": True}}


def test_shallow_json_echo_is_still_recovered() -> None:
    value = {"rows": [1, 2, 3]}
    record = _tool_record(value)
    out = recover_tool_results_from_echo([record], [_chat_echo("call_A", '{"rows": [1, 2, 3]}')])
    assert out[0]["extensions"].get(SOURCE_EXT) == SOURCE_MODEL_REQUEST_ECHO
    assert out[0]["result"] == {"value": value}


def test_invalid_json_echo_still_falls_through_to_no_match() -> None:
    record = _tool_record({"rows": 1})
    out = recover_tool_results_from_echo([record], [_chat_echo("call_A", "{not json")])
    assert out[0]["extensions"][ECHO_RECOVERY_EXT] == ECHO_NO_MATCH
