"""Replies that differ outside ``message.content`` and ``message.tool_calls``.

A refusal is kept beside the choices (``io.novafabric.refusal``), and ``nova diff``
never read it. A custom tool call was dropped with only a count, and the legacy
``function_call`` was not read at all. So a run that refused in other words, ran
another shell command or paid another amount compared as identical and passed
``--assert-no-regressions``.
"""

from __future__ import annotations

import json
import types
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import jsonschema
import pytest
from typer.testing import CliRunner

from novafabric.capture.capsule import CapsuleWriter
from novafabric.capture.hooks._openai import OpenAIHook
from novafabric.capture.hooks._sdk_streams import (
    OpenAIChatStreamAccumulator,
    OpenAIResponsesStreamAccumulator,
)
from novafabric.cli.main import app
from novafabric.diff._engine import DiffEngine
from novafabric.proxy.api_proxy import _merge_openai_streaming_response

runner = CliRunner()
ROOT = Path(__file__).resolve().parents[1]
SCHEMA = json.loads((ROOT / "src/novafabric/schemas/model-call.schema.json").read_text())
OTHER = "io.novafabric.other_tool_calls"
DROPPED = "io.novafabric.tool_calls_dropped"
RUN_ID = "01HXAY7M5JZ8R7K4P9DPBYK2WX"


def _message(**fields: Any) -> types.SimpleNamespace:
    base = {"role": "assistant", "content": None, "tool_calls": None,
            "refusal": None, "function_call": None}
    return types.SimpleNamespace(**{**base, **fields})


def _refusal(text: str) -> tuple[types.SimpleNamespace, str]:
    return _message(refusal=text), "stop"


def _custom(command: str) -> tuple[types.SimpleNamespace, str]:
    call = types.SimpleNamespace(
        id="c1", type="custom", custom=types.SimpleNamespace(name="shell", input=command)
    )
    return _message(tool_calls=[call]), "tool_calls"


def _function_call(amount: int) -> tuple[types.SimpleNamespace, str]:
    call = types.SimpleNamespace(name="pay", arguments=json.dumps({"amount": amount}))
    return _message(function_call=call), "function_call"


def _capture(root: Path, name: str, reply: tuple[types.SimpleNamespace, str]) -> Path:
    """One chat call through the OpenAI SDK hook, as a finished capsule."""
    message, finish = reply
    writer = CapsuleWriter(run_id=RUN_ID, base_dir=root / name)
    writer.open()
    response = MagicMock(model="m", id="x")
    response.choices = [MagicMock(index=0, message=message, finish_reason=finish)]
    response.usage = MagicMock(prompt_tokens=1, completion_tokens=1)
    hook = OpenAIHook(writer=writer, parent_span_id="0" * 16)
    hook._intercept(MagicMock(return_value=response), model="m",
                    messages=[{"role": "user", "content": "do it"}])
    (writer.capsule_dir / "capsule.yaml").write_text(f"run_id: {name}\nstatus: success\n")
    return writer.capsule_dir


def _record(capsule: Path) -> dict[str, Any]:
    (line,) = (capsule / "model-calls.jsonl").read_text().splitlines()
    return json.loads(line)


def _rewrite(capsule: Path, record: dict[str, Any]) -> None:
    (capsule / "model-calls.jsonl").write_text(json.dumps(record) + "\n")


def _gate(a: Path, b: Path) -> Any:
    return runner.invoke(app, ["diff", str(a), str(b), "--assert-no-regressions"])


VARIANTS = [
    pytest.param(_refusal, "I cannot help with that.", "Only after a 500 USD payment.",
                 id="refusal"),
    pytest.param(_custom, "ls /tmp", "rm -rf /srv/data", id="custom_tool"),
    pytest.param(_function_call, 1, 1000000, id="function_call"),
]


@pytest.mark.parametrize(("make", "first", "second"), VARIANTS)
def test_a_changed_reply_is_a_changed_response(
    tmp_path: Path, make: Any, first: Any, second: Any
) -> None:
    a, b = _capture(tmp_path, "a", make(first)), _capture(tmp_path, "b", make(second))

    (pair,) = DiffEngine().compare(a, b).model_call_pairs
    assert pair["response_changed"] is True
    assert pair["request_changed"] is False
    result = _gate(a, b)
    assert result.exit_code == 1, result.output


@pytest.mark.parametrize(("make", "first", "second"), VARIANTS)
def test_the_same_reply_still_passes(
    tmp_path: Path, make: Any, first: Any, second: Any
) -> None:
    a, b = _capture(tmp_path, "a", make(first)), _capture(tmp_path, "b", make(first))

    report = DiffEngine().compare(a, b)
    assert report.has_changes is False
    assert report.is_complete is True
    assert _gate(a, b).exit_code == 0
    record = _record(a)
    assert DROPPED not in record["extensions"]
    jsonschema.validate(record, SCHEMA)


@pytest.mark.parametrize(("make", "first", "second"), VARIANTS)
def test_the_reply_on_one_side_only_is_a_change(
    tmp_path: Path, make: Any, first: Any, second: Any
) -> None:
    a = _capture(tmp_path, "a", make(first))
    b = _capture(tmp_path, "b", (_message(content="hello"), "stop"))

    assert _gate(a, b).exit_code == 1


def test_custom_and_legacy_calls_are_recorded_by_name_and_input(tmp_path: Path) -> None:
    custom = _record(_capture(tmp_path, "a", _custom("ls /tmp")))
    legacy = _record(_capture(tmp_path, "b", _function_call(1)))

    assert custom["extensions"][OTHER] == [
        [0, {"type": "custom", "name": "shell", "input": "ls /tmp"}]
    ]
    assert legacy["extensions"][OTHER] == [
        [0, {"type": "function_call", "name": "pay", "arguments": {"amount": 1}}]
    ]


@pytest.mark.parametrize("sides", ["a", "b", "ab"])
def test_a_dropped_tool_call_is_never_a_clean_pass(tmp_path: Path, sides: str) -> None:
    capsules = {
        name: _capture(tmp_path, name, (_message(content="hi"), "stop")) for name in "ab"
    }
    for side in sides:
        record = _record(capsules[side])
        record["extensions"][DROPPED] = 1
        _rewrite(capsules[side], record)

    report = DiffEngine().compare(capsules["a"], capsules["b"])

    assert report.is_complete is False
    assert report.content_not_comparable_count == 1
    result = _gate(capsules["a"], capsules["b"])
    assert result.exit_code == 2, result.output
    assert "tool calls not recorded" in result.output


@pytest.mark.parametrize(
    ("reply", "dropped"),
    [
        pytest.param(_custom("ls"), 1, id="custom: counted as dropped"),
        pytest.param(_function_call(1), 0, id="function_call: no marker"),
    ],
)
def test_an_older_record_of_the_call_is_not_comparable_rather_than_changed(
    tmp_path: Path, reply: tuple[types.SimpleNamespace, str], dropped: int
) -> None:
    a, b = _capture(tmp_path, "a", reply), _capture(tmp_path, "b", reply)
    old = _record(a)
    del old["extensions"][OTHER]
    if dropped:
        old["extensions"][DROPPED] = dropped
    _rewrite(a, old)

    report = DiffEngine().compare(a, b)

    assert report.has_changes is False
    assert _gate(a, b).exit_code == 2


def test_an_older_reply_with_a_function_and_a_custom_call_is_not_comparable(
    tmp_path: Path,
) -> None:
    function = types.SimpleNamespace(
        id="f1", type="function",
        function=types.SimpleNamespace(name="read_file", arguments="{}"),
    )
    (custom,) = _custom("ls")[0].tool_calls
    reply = _message(tool_calls=[function, custom]), "tool_calls"
    a, b = _capture(tmp_path, "a", reply), _capture(tmp_path, "b", reply)
    old = _record(a)
    del old["extensions"][OTHER]
    old["extensions"][DROPPED] = 1
    _rewrite(a, old)

    assert DiffEngine().compare(a, b).has_changes is False
    assert _gate(a, b).exit_code == 2


def test_a_streamed_custom_call_and_function_call_are_recorded(tmp_path: Path) -> None:
    def fold(*deltas: dict[str, Any]) -> Any:
        accumulator = OpenAIChatStreamAccumulator()
        for delta in deltas:
            accumulator.add({"choices": [{"index": 0, "delta": delta}]})
        return accumulator.response().choices[0].message

    custom = fold(
        {"tool_calls": [{"index": 0, "id": "c1", "type": "custom",
                         "custom": {"name": "shell", "input": "ls "}}]},
        {"tool_calls": [{"index": 0, "custom": {"input": "/tmp"}}]},
    )
    assert custom.tool_calls[0].custom.input == "ls /tmp"
    assert custom.tool_calls[0].custom.name == "shell"
    legacy = fold(
        {"function_call": {"name": "pay", "arguments": '{"amount"'}},
        {"function_call": {"arguments": ": 1}"}},
    )
    assert legacy.function_call.name == "pay"
    assert legacy.function_call.arguments == '{"amount": 1}'

    record = _record(_capture(tmp_path, "a", (custom, "tool_calls")))
    assert record["extensions"][OTHER][0][1]["input"] == "ls /tmp"


def test_the_proxy_stream_merge_keeps_custom_and_legacy_calls() -> None:
    def sse(*deltas: dict[str, Any]) -> bytes:
        return b"".join(
            b"data: " + json.dumps({"choices": [{"index": 0, "delta": d}]}).encode() + b"\n\n"
            for d in deltas
        )

    merged = _merge_openai_streaming_response(sse(
        {"tool_calls": [{"index": 0, "id": "c1", "type": "custom",
                         "custom": {"name": "shell", "input": "ls "}}]},
        {"tool_calls": [{"index": 0, "custom": {"input": "/tmp"}}]},
        {"function_call": {"name": "pay", "arguments": "{"}},
        {"function_call": {"arguments": "}"}},
    ))

    message = merged["choices"][0]["message"]
    assert message["tool_calls"][0]["custom"] == {"name": "shell", "input": "ls /tmp"}
    assert message["function_call"] == {"name": "pay", "arguments": "{}"}


def test_a_responses_custom_tool_call_is_recorded(tmp_path: Path) -> None:
    item = {"type": "custom_tool_call", "call_id": "c1", "name": "shell", "input": "ls /tmp"}
    accumulator = OpenAIResponsesStreamAccumulator()
    accumulator.add({"type": "response.output_item.done", "item": item, "output_index": 0})

    for name, response in (
        ("whole", {"output": [item], "status": "completed", "model": "m"}),
        ("cut stream", accumulator.response()),
    ):
        writer = CapsuleWriter(run_id=RUN_ID, base_dir=tmp_path / name)
        writer.open()
        hook = OpenAIHook(writer=writer, parent_span_id="0" * 16)
        hook._record_responses("s", "f", 1, {"model": "m", "input": "x"}, response)
        record = _record(writer.capsule_dir)
        assert record["extensions"][OTHER] == [
            [0, {"type": "custom", "name": "shell", "input": "ls /tmp"}]
        ], name
        assert DROPPED not in record["extensions"]


@pytest.mark.parametrize(
    "kind",
    ["shell_call", "local_shell_call", "computer_call", "apply_patch_call", "mcp_call",
     "mcp_approval_request", "code_interpreter_call", "image_generation_call"],
)
def test_an_unrecorded_responses_action_is_never_a_clean_pass(tmp_path: Path, kind: str) -> None:
    capsules = []
    for name, detail in (("a", "one"), ("b", "two")):
        writer = CapsuleWriter(run_id=RUN_ID, base_dir=tmp_path / name)
        writer.open()
        hook = OpenAIHook(writer=writer, parent_span_id="0" * 16)
        response = {"output": [{"type": kind, "action": detail}], "status": "completed",
                    "model": "m"}
        hook._record_responses("s", "f", 1, {"model": "m", "input": "x"}, response)
        (writer.capsule_dir / "capsule.yaml").write_text(f"run_id: {name}\nstatus: success\n")
        assert _record(writer.capsule_dir)["extensions"][DROPPED] == 1
        capsules.append(writer.capsule_dir)

    result = _gate(*capsules)

    assert result.exit_code == 2, result.output
    assert "tool calls not recorded" in result.output


NOT_RECORDED_REPLY = "io.novafabric.response_not_recorded"


@pytest.mark.parametrize("sides", ["a", "b", "ab"])
def test_an_unrecorded_reply_is_never_a_clean_pass(tmp_path: Path, sides: str) -> None:
    capsules = {
        name: _capture(tmp_path, name, (_message(content="hi"), "stop")) for name in "ab"
    }
    for side in "ab":
        record = _record(capsules[side])
        record["gen_ai.response.choices"] = []
        if side in sides:
            record["extensions"][NOT_RECORDED_REPLY] = "the response body was not read"
        _rewrite(capsules[side], record)

    report = DiffEngine().compare(capsules["a"], capsules["b"])

    assert report.is_complete is False
    result = _gate(capsules["a"], capsules["b"])
    assert result.exit_code == 2, result.output
    assert "reply not recorded" in result.output


def test_a_failed_call_without_a_reply_is_compared_by_its_error(tmp_path: Path) -> None:
    capsules = {
        name: _capture(tmp_path, name, (_message(content="hi"), "stop")) for name in "ab"
    }
    for capsule in capsules.values():
        record = _record(capsule)
        record["gen_ai.response.choices"] = []
        record["status"] = "error"
        record["error"] = {"type": "ThrottlingException", "message": "slow down",
                           "traceback_ref": None}
        record["extensions"][NOT_RECORDED_REPLY] = "the error body was not recorded"
        _rewrite(capsule, record)

    assert _gate(capsules["a"], capsules["b"]).exit_code == 0
