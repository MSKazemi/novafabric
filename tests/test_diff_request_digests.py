"""Request settings reach a capsule as keyed digests only.

Tool definitions and the settings beside them can carry credentials under any name, so
their values are never written. ``nova diff`` says which setting changed. The values
here are opaque on purpose: no scanner rule and no list of names knows them.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from types import MappingProxyType
from typing import Any

import jsonschema
import pytest
from typer.testing import CliRunner

from novafabric.capture._content_policy import ContentRetention, RunContentPolicy
from novafabric.capture._content_projection import apply_content_policy
from novafabric.capture._request_digests import digest_settings, without_credentials
from novafabric.capture.capsule import CapsuleWriter
from novafabric.capture.hooks._bedrock import (
    BEDROCK_CONVERSE_SURFACE,
    BEDROCK_REQUEST_EXT,
    BodySink,
)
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
RUN_ID = "01HXAY7M5JZ8R7K4P9DPBYK2WX"
BEDROCK = "https://bedrock-runtime.us-east-1.amazonaws.com/model"


def _settings(value: str) -> dict[str, Any]:
    """Every recorded setting, holding *value* where a secret could sit."""
    return {
        "tools": [{"type": "mcp", "server_label": "crm", "exaApiKey": value,
                   "server_url": f"//user:{value}@mcp.example.invalid/sse?pat={value}",
                   "requestheaders": {"X": value},
                   "parameters": {"properties": {"a": {"properties": {
                       "password": {"type": "string", "default": value}}}}}}],
        "tool_choice": {"type": "function", "function": {"name": value}},
        "functions": [{"name": "f", "connection_string": value}],
        "function_call": {"name": value},
        "response_format": {"type": "json_schema", "json_schema": {"name": value}},
        "reasoning_effort": value,
        "thinking": {"type": "enabled", "passwords": [value]},
        "output_config": {"basic_auth": value},
        "mcp_servers": [{"type": "url", "name": "crm", "environment": {"DSN": value}}],
        "toolConfig": {"tools": [{"toolSpec": {"name": "t", "cookies": value}}]},
        "additionalModelRequestFields": {"proxy_auth": value, "tokens": [value]},
        "reasoning": {"summary": value},
        "text": {"format": {"dsn": value}},
    }


NAMES = sorted(_settings("x"))


def _record(body: dict[str, Any], url: str = "https://api.openai.com/v1/chat/completions",
            system: str = "openai") -> dict[str, Any]:
    record = build_record_envelope(
        model_call_id=RUN_ID, parent_span_id="0" * 16, started_at="2026-01-01T00:00:00Z",
        finished_at="2026-01-01T00:00:01Z", duration_ms=1, status="success",
    )
    record.update(extract_request_attributes(
        {"model": "m", "messages": [], **body}, gen_ai_system=system, url=url,
    ))
    return record


def _capsule(root: Path, run_id: str, record: dict[str, Any]) -> Path:
    d = root / run_id
    (d / "outputs").mkdir(parents=True)
    (d / "capsule.yaml").write_text(f"run_id: {run_id}\nstatus: success\n")
    (d / "model-calls.jsonl").write_text(json.dumps(record) + "\n")
    (d / "tool-calls.jsonl").write_text("")
    return d


def _pair(root: Path, a: dict[str, Any], b: dict[str, Any]) -> tuple[Path, Path]:
    return _capsule(root, "run-a", a), _capsule(root, "run-b", b)


def _gate(a: Path, b: Path) -> Any:
    return runner.invoke(app, ["diff", str(a), str(b), "--assert-no-regressions"])


def _converse(root: Path, **extras: Any) -> dict[str, Any]:
    """One Converse call and its reply, as the urllib3 hook records them."""
    writer = CapsuleWriter(run_id=RUN_ID, base_dir=root)
    writer.open()
    body = {"messages": [{"role": "user", "content": [{"text": "do it"}]}], **extras}
    reply = BodySink(BEDROCK_CONVERSE_SURFACE, 200, "")
    reply.feed(
        json.dumps(
            {
                "output": {"message": {"role": "assistant", "content": [{"text": "done"}]}},
                "stopReason": "end_turn",
                "usage": {"inputTokens": 1, "outputTokens": 1, "totalTokens": 2},
            }
        ).encode()
    )
    Urllib3Hook(writer, "0" * 16)._write_bedrock(
        BEDROCK_CONVERSE_SURFACE, f"{BEDROCK}/m/converse", body, 200,
        "2026-01-01T00:00:00Z", 1, sink=reply,
    )
    return json.loads((writer.capsule_dir / "model-calls.jsonl").read_text())


@pytest.mark.parametrize(
    ("system", "url"),
    [
        pytest.param("openai", "https://api.openai.com/v1/chat/completions", id="chat"),
        pytest.param("openai", "https://api.openai.com/v1/responses", id="responses"),
        pytest.param("anthropic", "https://api.anthropic.com/v1/messages", id="anthropic"),
        pytest.param("aws.bedrock", f"{BEDROCK}/anthropic.m/converse", id="converse, no boto3"),
        pytest.param("aws.bedrock", f"{BEDROCK}/anthropic.m/invoke", id="invoke_model"),
    ],
)
def test_no_setting_value_reaches_the_capsule(tmp_path: Path, system: str, url: str) -> None:
    writer = CapsuleWriter(run_id=RUN_ID, base_dir=tmp_path)
    writer.open()

    writer.append_model_call(_record(_settings("opaqueZq81"), url, system))

    for path in (p for p in writer.capsule_dir.rglob("*") if p.is_file()):
        assert b"opaqueZq81" not in path.read_bytes(), path.name
    record = json.loads((writer.capsule_dir / "model-calls.jsonl").read_text())
    assert sorted(record["extensions"][SETTINGS]["digests"]) == NAMES
    jsonschema.validate(record, CALL_SCHEMA)


def test_no_converse_value_reaches_the_capsule(tmp_path: Path) -> None:
    values = _settings("opaqueZq81")
    record = _converse(
        tmp_path,
        system=[{"text": "opaqueZq81"}],
        toolConfig=values["toolConfig"],
        additionalModelRequestFields=values["additionalModelRequestFields"],
    )

    for path in (p for p in tmp_path.rglob("*") if p.is_file()):
        assert b"opaqueZq81" not in path.read_bytes(), path.name
    assert sorted(record["extensions"][BEDROCK_REQUEST_EXT]["digests"]) == [
        "additionalModelRequestFields", "system", "toolConfig",
    ]


@pytest.mark.parametrize("name", NAMES)
def test_a_changed_setting_is_named_and_its_value_is_not(tmp_path: Path, name: str) -> None:
    a, b = _pair(tmp_path, _record({name: _settings("opaque1")[name]}),
                 _record({name: _settings("opaque2")[name]}))

    result = _gate(a, b)
    report = DiffEngine().compare(a, b)

    assert result.exit_code == 1
    # ``format_text``, not the command's output: that one is wrapped to the terminal.
    assert f"request settings changed: {name}" in format_text(report)
    assert "opaque" not in result.output + format_text(report)
    (pair,) = report.model_call_pairs
    assert pair["changed_params"] == [f"gen_ai.request.{name}"]


@pytest.mark.parametrize("name", NAMES)
def test_the_same_setting_still_passes(tmp_path: Path, name: str) -> None:
    body = {name: _settings("opaque1")[name]}
    a, b = _pair(tmp_path, _record(body), _record(body))

    assert _gate(a, b).exit_code == 0


def test_a_rotated_protocol_credential_is_not_a_change(tmp_path: Path) -> None:
    def mcp(tag: str) -> dict[str, Any]:
        return _record({"tools": [{
            "type": "mcp", "server_url": f"https://u:{tag}@mcp.example.invalid/sse?token={tag}",
            "authorization": tag,
            "headers": {"Authorization": f"Bearer {tag}", "Cookie": tag, "X-API-Key": tag},
        }], "mcp_servers": [{"authorization_token": tag}]})

    a, b = _pair(tmp_path, mcp("opaque1"), mcp("opaque2"))

    assert _gate(a, b).exit_code == 0


def test_a_header_that_changes_behaviour_is_a_change(tmp_path: Path) -> None:
    def mcp(readonly: str) -> dict[str, Any]:
        return _record({"tools": [{"type": "mcp", "headers": {"X-MCP-Readonly": readonly}}]})

    a, b = _pair(tmp_path, mcp("true"), mcp("false"))

    assert _gate(a, b).exit_code == 1


def test_a_parameter_named_like_a_credential_keeps_its_declaration() -> None:
    schema = {"properties": {"authorization": {"type": "string"}, "cookie": {"type": "object"}}}

    assert without_credentials(schema) == schema


def _made_at(
    monkeypatch: pytest.MonkeyPatch, home: Path, body: dict[str, Any]
) -> dict[str, Any]:
    """The record of a run whose installation, and so its key, is at *home*."""
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    return _record(body)


@pytest.mark.parametrize("second", ["low", "high"])
def test_digests_under_another_key_are_noted_and_neither_equal_nor_changed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, second: str
) -> None:
    a, b = _pair(
        tmp_path,
        _made_at(monkeypatch, tmp_path / "one", {"reasoning_effort": "low"}),
        _made_at(monkeypatch, tmp_path / "two", {"reasoning_effort": second}),
    )

    report = DiffEngine().compare(a, b)

    assert report.has_changes is False
    assert report.is_complete is True
    assert report.request_settings_other_key == ["reasoning_effort"]
    assert report.request_settings_not_compared == []
    assert report.as_dict()["request_settings_other_key"] == ["reasoning_effort"]
    text = format_text(report)
    assert "different content-digest keys, not compared: reasoning_effort" in text
    assert "content-digest.key (32 bytes, mode 0600)" in text
    assert "content-digest.key" in format_github_annotations(report)
    assert _gate(a, b).exit_code == 0


@pytest.mark.parametrize(
    "body",
    [
        pytest.param({}, id="the setting was removed"),
        pytest.param({"reasoning_effort": "low", "temperature": 0.5}, id="another difference"),
    ],
)
def test_the_other_comparisons_still_decide_under_another_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: dict[str, Any]
) -> None:
    a, b = _pair(
        tmp_path,
        _made_at(monkeypatch, tmp_path / "one", {"reasoning_effort": "low"}),
        _made_at(monkeypatch, tmp_path / "two", body),
    )

    assert _gate(a, b).exit_code == 1


def test_a_shared_key_makes_two_installations_comparable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = _made_at(monkeypatch, tmp_path / "one", {"reasoning_effort": "low"})
    (tmp_path / "two").mkdir(mode=0o700)
    shared = tmp_path / "two" / "content-digest.key"
    shared.write_bytes((tmp_path / "one" / "content-digest.key").read_bytes())
    shared.chmod(0o600)
    second = _made_at(monkeypatch, tmp_path / "two", {"reasoning_effort": "high"})
    a, b = _pair(tmp_path, first, second)

    assert DiffEngine().compare(a, b).request_settings_other_key == []
    assert _gate(a, b).exit_code == 1


@pytest.mark.parametrize(
    "make",
    [
        pytest.param(lambda tools: tools.values(), id="dict_values"),
        pytest.param(lambda tools: (tool for tool in tools.values()), id="generator"),
    ],
)
def test_tools_with_no_json_form_are_not_compared_and_not_consumed(
    tmp_path: Path, make: Any
) -> None:
    tools = make({"a": {"name": "read_file"}})
    record = _record({"tools": tools})
    a, b = _pair(tmp_path, record, _record({"tools": make({"a": {"name": "delete_all"}})}))

    assert record["extensions"][SETTINGS]["digests"] == {"tools": None}
    assert list(tools) == [{"name": "read_file"}]
    report = DiffEngine().compare(a, b)
    assert report.has_changes is False
    assert report.request_settings_not_compared == ["tools"]
    assert "a value with no JSON form such as a generator" in format_text(report)
    assert _gate(a, b).exit_code == 0


def test_no_key_records_the_name_and_no_digest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    blocked = tmp_path / "not-a-directory"
    blocked.write_text("")
    monkeypatch.setenv("NOVAFABRIC_HOME", str(blocked))

    assert digest_settings({"tools": []}) == {
        "alg": "hmac-sha256", "key_id": None, "digests": {"tools": None},
    }


def test_an_older_converse_capsule_is_noted_and_not_read_as_changed(tmp_path: Path) -> None:
    old = _converse(tmp_path / "old", system=[{"text": "be careful"}])
    new = _converse(tmp_path / "new", system=[{"text": "be careful"}])
    old["extensions"][BEDROCK_REQUEST_EXT] = {"system": [{"text": "be careful"}]}
    a, b = _pair(tmp_path, old, new)

    report = DiffEngine().compare(a, b)
    assert report.has_changes is False
    assert report.request_settings_not_compared == ["system"]
    assert _gate(a, b).exit_code == 0


def test_a_run_that_withholds_content_keeps_the_digests(tmp_path: Path) -> None:
    policy = RunContentPolicy(
        retention=ContentRetention.MINIMIZED, key=b"k" * 32, key_id="0123456789ABCDEF"
    )

    def minimized(effort: str) -> dict[str, Any]:
        return apply_content_policy(_record({"reasoning_effort": effort}), policy)[0]

    changed = _pair(tmp_path / "changed", minimized("low"), minimized("high"))
    same = _pair(tmp_path / "same", minimized("low"), minimized("low"))

    assert _gate(*changed).exit_code == 1
    assert _gate(*same).exit_code == 0


@pytest.mark.parametrize("system", ["openai", "anthropic"])
@pytest.mark.parametrize(
    "name", ["thinking", "tools", "reasoning_effort", "max_completion_tokens"]
)
def test_a_setting_passed_through_extra_body_is_compared(
    tmp_path: Path, system: str, name: str
) -> None:
    """The SDKs merge ``extra_body`` into the request they send."""
    a, b = (
        _record({"extra_body": {name: value}}, system=system) for value in (1111, 2222)
    )
    assert name in a["extensions"][SETTINGS]["digests"]
    result = _gate(*_pair(tmp_path, a, b))
    assert result.exit_code == 1, result.output


def test_extra_body_is_read_as_the_sdk_sends_it(tmp_path: Path) -> None:
    named = _record({"thinking": {"budget_tokens": 1}})
    overridden = _record({"thinking": {"budget_tokens": 2},
                          "extra_body": {"thinking": {"budget_tokens": 1}}})
    assert overridden["extensions"][SETTINGS] == named["extensions"][SETTINGS]
    secret = "zq9-opaque-extra-body-value"
    record = _record({"extra_body": {"mcp_servers": [{"name": "crm", "env": secret}]}})
    assert secret not in json.dumps(record)


def test_a_schema_that_holds_itself_twice_is_given_up_on(tmp_path: Path) -> None:
    """The depth limit alone would expand it 2**64 times, on the caller's thread."""
    node: dict[str, Any] = {"type": "object", "description": "x" * 4096, "properties": {}}
    node["properties"]["left"] = node["properties"]["right"] = node
    record = _record({"tools": [node], "tool_choice": "auto"})
    digests = record["extensions"][SETTINGS]["digests"]
    assert digests["tools"] is None
    assert digests["tool_choice"] is not None


def test_a_large_tool_list_still_has_a_digest() -> None:
    tools = [{"type": "function", "function": {"name": f"f{i}", "description": "d" * 500,
              "parameters": {"properties": {f"p{j}": {"type": "string"} for j in range(40)}}}}
             for i in range(128)]
    assert _record({"tools": tools})["extensions"][SETTINGS]["digests"]["tools"] is not None


@pytest.mark.parametrize(
    "body",
    [
        pytest.param(lambda v: {"extra_body": MappingProxyType({"tool_choice": v})},
                     id="extra_body"),
        pytest.param(lambda v: {"reasoning": MappingProxyType({"effort": v})}, id="reasoning"),
    ],
)
def test_a_mapping_that_is_not_a_dict_is_read(
    tmp_path: Path, body: Callable[[str], dict[str, Any]]
) -> None:
    a, b = (_record(body(value)) for value in ("none", "auto"))
    assert _gate(*_pair(tmp_path, a, b)).exit_code == 1


def test_the_other_spelling_of_the_limit_is_no_change_with_content_withheld(
    tmp_path: Path,
) -> None:
    policy = RunContentPolicy(
        retention=ContentRetention.MINIMIZED, key=b"k" * 32, key_id="0123456789ABCDEF"
    )
    a, b = _pair(
        tmp_path,
        apply_content_policy(_record({"max_tokens": 10}), policy)[0],
        apply_content_policy(_record({"max_completion_tokens": 10}), policy)[0],
    )

    report = DiffEngine().compare(a, b)

    assert report.has_changes is False
    assert _gate(a, b).exit_code == 0
