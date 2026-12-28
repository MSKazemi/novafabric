"""Request settings that change what a model may do are recorded and compared.

``max_completion_tokens`` (OpenAI's current name for ``max_tokens``), the tool
definitions, ``tool_choice``, ``response_format`` and ``reasoning_effort`` were not
recorded, so a run whose only tool went from ``read_file`` to ``delete_all``
compared as identical and passed ``--assert-no-regressions``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import jsonschema
import pytest
from typer.testing import CliRunner

from novafabric.capture._content_policy import ContentRetention
from novafabric.capture._content_projection import apply_content_policy
from novafabric.capture.capsule import CapsuleWriter
from novafabric.capture.hooks._bedrock import BEDROCK_CONVERSE_SURFACE, MAX_VERBATIM_BYTES, BodySink
from novafabric.capture.hooks._otel_genai import (
    build_record_envelope,
    extract_request_attributes,
)
from novafabric.capture.hooks._urllib3 import Urllib3Hook
from novafabric.cli.main import app
from novafabric.diff._engine import DiffEngine
from novafabric.diff._format import format_github_annotations, format_text

runner = CliRunner()
ROOT = Path(__file__).resolve().parents[1]
CALL_SCHEMA = json.loads((ROOT / "src/novafabric/schemas/model-call.schema.json").read_text())
SETTINGS = "io.novafabric.request_settings"


def _tool(name: str, description: str = "") -> dict[str, Any]:
    function = {"name": name, "description": description, "parameters": {"type": "object"}}
    return {"type": "function", "function": function}


def _record(body: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
    request = {"model": "m", "messages": [{"role": "user", "content": "do it"}], **body}
    record = build_record_envelope(
        model_call_id="01HXAY7M5JZ8R7K4P9DPBYK2WX", parent_span_id="0" * 16,
        started_at="2026-01-01T00:00:00Z", finished_at="2026-01-01T00:00:01Z",
        duration_ms=1, status="success",
    )
    record.update(extract_request_attributes(request, gen_ai_system="openai", **kwargs))
    return record


def _without_settings(record: dict[str, Any]) -> dict[str, Any]:
    """As a capsule written before the settings were recorded holds the call."""
    old = json.loads(json.dumps(record))
    settings = old["extensions"].pop(SETTINGS)
    if "max_completion_tokens" in settings["digests"]:
        del old["gen_ai.request.max_tokens"]
    return old


def _capsule(root: Path, run_id: str, record: dict[str, Any]) -> Path:
    d = root / run_id
    (d / "outputs").mkdir(parents=True)
    (d / "capsule.yaml").write_text(f"run_id: {run_id}\nstatus: success\n")
    (d / "model-calls.jsonl").write_text(json.dumps(record) + "\n")
    (d / "tool-calls.jsonl").write_text("")
    return d


def _pair(tmp_path: Path, a: dict[str, Any], b: dict[str, Any]) -> tuple[Path, Path]:
    return _capsule(tmp_path, "run-a", a), _capsule(tmp_path, "run-b", b)


def _gate(a: Path, b: Path) -> Any:
    return runner.invoke(app, ["diff", str(a), str(b), "--assert-no-regressions"])


FIELDS = [
    pytest.param("max_completion_tokens", 10, 4000, "max_tokens", id="max_completion_tokens"),
    pytest.param("tools", [_tool("read_file")], [_tool("delete_all")], "tools", id="tools"),
    pytest.param("tool_choice", "none", "auto", "tool_choice", id="tool_choice"),
    pytest.param("response_format", {"type": "text"}, {"type": "json_object"},
                 "response_format", id="response_format"),
    pytest.param("reasoning_effort", "low", "high", "reasoning_effort", id="reasoning_effort"),
    pytest.param("reasoning", {"effort": "low"}, {"effort": "high"}, "reasoning",
                 id="responses reasoning"),
    pytest.param("text", {"format": {"type": "text"}}, {"format": {"type": "json_object"}},
                 "text", id="responses text format"),
    pytest.param("functions", [{"name": "a"}], [{"name": "b"}], "functions", id="functions"),
    pytest.param("function_call", "none", "auto", "function_call", id="function_call"),
]


@pytest.mark.parametrize(("key", "first", "second", "name"), FIELDS)
def test_a_changed_setting_is_a_changed_request(
    tmp_path: Path, key: str, first: Any, second: Any, name: str
) -> None:
    a, b = _pair(tmp_path, _record({key: first}), _record({key: second}))

    (pair,) = DiffEngine().compare(a, b).model_call_pairs
    assert pair["request_changed"] is True
    assert pair["changed_params"] == [f"gen_ai.request.{name}"]
    assert _gate(a, b).exit_code == 1


@pytest.mark.parametrize(("key", "first", "second", "name"), FIELDS)
def test_the_same_setting_still_passes(
    tmp_path: Path, key: str, first: Any, second: Any, name: str
) -> None:
    a, b = _pair(tmp_path, _record({key: first}), _record({key: first}))

    report = DiffEngine().compare(a, b)
    assert report.has_changes is False
    assert report.is_complete is True
    jsonschema.validate(_record({key: first}), CALL_SCHEMA)


@pytest.mark.parametrize(("key", "first", "second", "name"), FIELDS)
def test_a_setting_set_on_one_side_only_is_a_change(
    tmp_path: Path, key: str, first: Any, second: Any, name: str
) -> None:
    a, b = _pair(tmp_path, _record({key: first}), _record({}))

    assert _gate(a, b).exit_code == 1


def test_max_completion_tokens_is_recorded_as_max_tokens(tmp_path: Path) -> None:
    assert _record({"max_completion_tokens": 10})["gen_ai.request.max_tokens"] == 10
    a, b = _pair(tmp_path, _record({"max_tokens": 10}), _record({"max_completion_tokens": 10}))

    assert DiffEngine().compare(a, b).has_changes is False


@pytest.mark.parametrize(("key", "first", "second", "name"), FIELDS)
def test_an_older_capsule_does_not_read_as_changed(
    tmp_path: Path, key: str, first: Any, second: Any, name: str
) -> None:
    new = _record({key: first})
    a, b = _pair(tmp_path, _without_settings(new), new)

    report = DiffEngine().compare(a, b)

    assert report.has_changes is False
    assert report.is_complete is True
    assert report.request_settings_not_compared == [key]
    assert report.as_dict()["request_settings_not_compared"] == [key]
    assert key in format_text(report)
    assert key in format_github_annotations(report)
    assert _gate(a, b).exit_code == 0


def test_an_older_max_tokens_is_still_compared(tmp_path: Path) -> None:
    a, b = _pair(
        tmp_path,
        _without_settings(_record({"max_tokens": 10})),
        _record({"max_completion_tokens": 4000}),
    )

    assert _gate(a, b).exit_code == 1


def test_unset_sentinels_and_nulls_are_not_settings() -> None:
    sentinel = type("NotGiven", (), {})()
    record = _record({"tools": sentinel, "tool_choice": None, "text": "a prompt"})

    assert record["extensions"][SETTINGS]["digests"] == {}


def test_a_run_that_withholds_content_still_compares_settings(tmp_path: Path) -> None:
    from novafabric.capture._content_policy import RunContentPolicy

    policy = RunContentPolicy(
        retention=ContentRetention.MINIMIZED, key=b"k" * 32, key_id="0123456789ABCDEF"
    )

    def minimized(record: dict[str, Any]) -> dict[str, Any]:
        return apply_content_policy(record, policy)[0]

    read = _record({"tools": [_tool("read_file")]})
    delete = _record({"tools": [_tool("delete_all")]})
    changed = _pair(tmp_path / "changed", minimized(read), minimized(delete))
    same = _pair(tmp_path / "same", minimized(read), minimized(read))
    older = _pair(
        tmp_path / "older", minimized(_without_settings(read)), minimized(read)
    )

    assert "delete_all" not in json.dumps(minimized(delete))
    assert minimized(delete)["extensions"][SETTINGS] == delete["extensions"][SETTINGS]
    assert _gate(*changed).exit_code == 1
    assert _gate(*same).exit_code == 0
    report = DiffEngine().compare(*older)
    assert report.has_changes is False
    assert report.request_settings_not_compared == ["tools"]


def test_a_capture_records_the_settings_through_the_sdk_hook(tmp_path: Path) -> None:
    from novafabric.capture.capsule import CapsuleWriter
    from novafabric.capture.hooks._openai import OpenAIHook

    writer = CapsuleWriter(run_id="01HXAY7M5JZ8R7K4P9DPBYK2WX", base_dir=tmp_path)
    writer.open()
    response = MagicMock(model="m", id="x")
    response.choices = []
    hook = OpenAIHook(writer=writer, parent_span_id="0" * 16)

    hook._intercept(MagicMock(return_value=response), model="m", messages=[],
                    tools=[_tool("read_file")], reasoning_effort="low")

    record = json.loads((writer.capsule_dir / "model-calls.jsonl").read_text())
    assert set(record["extensions"][SETTINGS]["digests"]) == {"tools", "reasoning_effort"}
    assert "read_file" not in json.dumps(record)


def test_a_run_without_any_setting_does_not_pass_an_older_capsule_silently(
    tmp_path: Path,
) -> None:
    older = _without_settings(_record({"tools": [_tool("read_file")]}))
    a, b = _pair(tmp_path, older, _record({}))

    report = DiffEngine().compare(a, b)
    assert report.has_changes is False
    assert report.request_settings_not_compared == ["settings"]
    assert "not compared: settings" in format_text(report)
    assert _gate(a, b).exit_code == 0


# ── Bedrock Converse ─────────────────────────────────────────────────────────

CONVERSE_URL = "https://bedrock-runtime.us-east-1.amazonaws.com/model/m/converse"


_CONVERSE_REPLY = {
    "output": {"message": {"role": "assistant", "content": [{"text": "done"}]}},
    "stopReason": "end_turn",
    "usage": {"inputTokens": 1, "outputTokens": 1, "totalTokens": 2},
}


def _converse(root: Path, **extras: Any) -> dict[str, Any]:
    """One Converse call and its reply, as the urllib3 hook records them."""
    writer = CapsuleWriter(run_id="01HXAY7M5JZ8R7K4P9DPBYK2WX", base_dir=root)
    writer.open()
    body = {"messages": [{"role": "user", "content": [{"text": "do it"}]}], **extras}
    reply = BodySink(BEDROCK_CONVERSE_SURFACE, 200, "")
    reply.feed(json.dumps(_CONVERSE_REPLY).encode())
    Urllib3Hook(writer, "0" * 16)._write_bedrock(
        BEDROCK_CONVERSE_SURFACE, CONVERSE_URL, body, 200, "2026-01-01T00:00:00Z", 1,
        sink=reply,
    )
    return json.loads((writer.capsule_dir / "model-calls.jsonl").read_text())


def _tool_config(name: str) -> dict[str, Any]:
    return {"tools": [{"toolSpec": {"name": name, "inputSchema": {"json": {}}}}]}


CONVERSE_FIELDS = [
    pytest.param("toolConfig", _tool_config("read_file"), _tool_config("delete_all"),
                 id="toolConfig"),
    pytest.param("system", [{"text": "be careful"}], [{"text": "delete freely"}], id="system"),
    pytest.param("additionalModelRequestFields", {"top_k": 1}, {"top_k": 50}, id="additional"),
]


@pytest.mark.parametrize(("key", "first", "second"), CONVERSE_FIELDS)
def test_a_changed_converse_request_is_a_changed_request(
    tmp_path: Path, key: str, first: Any, second: Any
) -> None:
    a, b = _pair(tmp_path, _converse(tmp_path / "1", **{key: first}),
                 _converse(tmp_path / "2", **{key: second}))

    (pair,) = DiffEngine().compare(a, b).model_call_pairs
    assert pair["request_changed"] is True
    assert pair["changed_params"] == [f"gen_ai.request.{key}"]
    assert _gate(a, b).exit_code == 1


@pytest.mark.parametrize(("key", "first", "second"), CONVERSE_FIELDS)
def test_the_same_converse_request_still_passes(
    tmp_path: Path, key: str, first: Any, second: Any
) -> None:
    record = _converse(tmp_path / "1", **{key: first})
    a, b = _pair(tmp_path, record, _converse(tmp_path / "2", **{key: first}))

    report = DiffEngine().compare(a, b)
    assert report.has_changes is False
    assert report.is_complete is True
    # ``{}`` would say that no setting was set.
    assert SETTINGS not in record["extensions"]


SCHEMA_COPIES = [
    pytest.param(json.loads((ROOT / copy / "model-call.schema.json").read_text()), id=copy)
    for copy in ("schemas", "src/novafabric/schemas", "ui/dashboard/src/data/schemas")
]
_BYTES = {"format": "png", "source": {"bytes": "aGk="}}
_TOOL_USE = {"toolUseId": "t1", "name": "read_file", "input": {"path": "a"}}
_TOOL_RESULT = {"toolUseId": "t1", "content": [{"text": "ok"}], "status": "success"}

#: One block per member of the Converse ``ContentBlock`` union, as AWS documents it.
CONVERSE_BLOCKS: dict[str, Any] = {
    "text": "do it",
    "image": _BYTES,
    "document": {"name": "notes", "source": {"text": "hi"}},
    "video": _BYTES,
    "audio": _BYTES,
    "toolUse": _TOOL_USE,
    "toolResult": _TOOL_RESULT,
    "guardContent": {"text": {"text": "check me"}},
    "cachePoint": {"type": "default"},
    "reasoningContent": {"reasoningText": {"text": "because", "signature": "s"}},
    "citationsContent": {"content": [{"text": "cited"}]},
    "searchResult": {"source": "s", "title": "t", "content": [{"text": "x"}]},
    "toolAddition": {"tool": {"name": "read_file"}},
    "toolRemoval": {"tool": {"name": "read_file"}},
}


def test_a_converse_record_fits_the_model_call_schema(tmp_path: Path) -> None:
    jsonschema.validate(_converse(tmp_path), CALL_SCHEMA)


def test_a_converse_tool_turn_fits_the_model_call_schema(tmp_path: Path) -> None:
    messages = [
        {"role": "user", "content": [{"text": "read a"}]},
        {"role": "assistant", "content": [{"toolUse": _TOOL_USE}]},
        {"role": "user", "content": [{"toolResult": _TOOL_RESULT}]},
    ]
    record = _converse(tmp_path, messages=messages)

    assert record["gen_ai.request.messages"] == messages
    jsonschema.validate(record, CALL_SCHEMA)


def _with_block(schema: dict[str, Any], block: Any) -> dict[str, Any]:
    record = _record({})
    if "pattern" in schema["properties"]["schema_version"]:  # the v1.0 target in schemas/
        record["schema_version"] = "1.0.0"
    record.update({"gen_ai.response.model": "m", "gen_ai.response.choices": [],
                   "gen_ai.usage.input_tokens": 1, "gen_ai.usage.output_tokens": 1})
    record["gen_ai.request.messages"] = [{"role": "user", "content": [block]}]
    return record


@pytest.mark.parametrize("schema", SCHEMA_COPIES)
@pytest.mark.parametrize("key", CONVERSE_BLOCKS)
def test_each_converse_block_fits_every_schema_copy(schema: dict[str, Any], key: str) -> None:
    jsonschema.validate(_with_block(schema, {key: CONVERSE_BLOCKS[key]}), schema)


@pytest.mark.parametrize("schema", SCHEMA_COPIES)
@pytest.mark.parametrize(
    "block",
    [
        {"type": "text", "text": "x"},
        {"type": "image", "source": {"kind": "url", "uri": "https://example.test/a.png"}},
        {"type": "text", "text": "x", "cache_control": {"type": "ephemeral"}},
    ],
)
def test_a_block_that_was_valid_before_stays_valid(
    schema: dict[str, Any], block: dict[str, Any]
) -> None:
    jsonschema.validate(_with_block(schema, block), schema)


@pytest.mark.parametrize("schema", SCHEMA_COPIES)
@pytest.mark.parametrize(
    "block",
    [
        {},
        {"txt": "x"},
        {"toolresult": _TOOL_RESULT},
        {"text": "x", "toolUse": _TOOL_USE},
        {"text": "x", "extra": 1},
        {"text": 5},
        {"text": None},
        {"toolUse": {}},
        {"toolUse": {"name": "read_file", "input": {}}},
        {"toolResult": {"toolUseId": "t1"}},
        {"image": {"format": "png"}},
        {"reasoningContent": {}},
        {"citationsContent": "x"},
        {"type": "bogus"},
        {"type": "tool_use", "toolUse": _TOOL_USE},
        {"source": {"kind": "inline"}},
        {"type": "image", "source": {}},
        "a bare string",
    ],
)
def test_a_malformed_block_is_rejected(schema: dict[str, Any], block: Any) -> None:
    jsonschema.validate(_with_block(schema, {"type": "text", "text": "x"}), schema)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(_with_block(schema, block), schema)


def test_the_schema_names_every_converse_block_the_aws_sdk_knows() -> None:
    botocore_session = pytest.importorskip("botocore.session")
    model = botocore_session.get_session().get_service_model("bedrock-runtime")
    documented = set(model.shape_for("ContentBlock").members)
    named = set(CALL_SCHEMA["$defs"]["ConverseContentBlock"]["properties"])

    assert documented <= named
    assert named == set(CONVERSE_BLOCKS)


def test_older_converse_captures_that_dropped_a_large_request_are_noted(
    tmp_path: Path,
) -> None:
    record = _converse(tmp_path / "1", system=[{"text": "be careful"}])
    record["extensions"]["io.novafabric.bedrock.request"] = {
        "omitted": f"larger than {MAX_VERBATIM_BYTES} bytes"
    }
    a, b = _pair(tmp_path, record, record)

    report = DiffEngine().compare(a, b)
    assert report.has_changes is False
    assert report.request_settings_not_compared == ["settings"]
    assert _gate(a, b).exit_code == 0


def test_an_invoke_model_request_keeps_its_tool_settings() -> None:
    url = CONVERSE_URL.replace("/model/m/converse", "/model/anthropic.claude-x/invoke")
    body = {"messages": [], "tools": [{"name": "read_file"}], "tool_choice": {"type": "any"}}

    attrs = extract_request_attributes(body, url=url, gen_ai_system="aws.bedrock")

    assert set(attrs["extensions"][SETTINGS]["digests"]) == {"tools", "tool_choice"}
