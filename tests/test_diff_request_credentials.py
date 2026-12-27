"""Credentials in a request's tool definitions never reach a capsule.

Recording the tool definitions also recorded what an MCP entry carries for its server:
``authorization``, ``headers``, ``authorization_token``. The values here are opaque on
purpose: no scanner rule knows them, so only their key can say what they are.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import jsonschema
import pytest
from typer.testing import CliRunner

from novafabric.capture._content_policy import ContentRetention, RunContentPolicy
from novafabric.capture._content_projection import apply_content_policy
from novafabric.capture._request_credentials import (
    CREDENTIAL_MARKER,
    mask_request_credentials,
)
from novafabric.capture.capsule import CapsuleWriter
from novafabric.capture.hooks._bedrock import BEDROCK_REQUEST_EXT, request_extension
from novafabric.capture.hooks._openai import OpenAIHook
from novafabric.capture.hooks._otel_genai import (
    build_record_envelope,
    extract_request_attributes,
)
from novafabric.cli.main import app

runner = CliRunner()
ROOT = Path(__file__).resolve().parents[1]
CALL_SCHEMA = json.loads((ROOT / "src/novafabric/schemas/model-call.schema.json").read_text())
SETTINGS = "io.novafabric.request_settings"
RUN_ID = "01HXAY7M5JZ8R7K4P9DPBYK2WX"
BEDROCK = "https://bedrock-runtime.us-east-1.amazonaws.com/model"


def _openai_mcp(tag: str) -> dict[str, Any]:
    return {"tools": [{
        "type": "mcp", "server_label": "crm",
        "server_url": f"https://user:opaque{tag}pw@mcp.example.invalid/sse?token=opaque{tag}q",
        "authorization": f"opaque{tag}auth",
        "headers": {"X-API-Key": f"opaque{tag}key", "Authorization": f"Basic opaque{tag}b",
                    "Cookie": f"sid=opaque{tag}c", "X-Thing": f"opaque{tag}thing"},
    }]}


def _anthropic_mcp(tag: str) -> dict[str, Any]:
    return {"mcp_servers": [{
        "type": "url", "name": "crm", "url": "https://mcp.example.invalid/sse",
        "authorization_token": f"opaque{tag}auth",
    }]}


def _shell(tag: str) -> dict[str, Any]:
    return {"tools": [{"type": "shell", "environment": {
        "type": "container_auto",
        "env": {"DB": f"opaque{tag}env"},
        "network_policy": {"type": "allowlist", "domain_secrets": [
            {"domain": "example.invalid", "name": "K", "value": f"opaque{tag}value"},
        ]},
    }}]}


def _converse(tag: str) -> dict[str, Any]:
    return {
        "toolConfig": {"tools": [{"toolSpec": {"name": "t", "headers": {"A": f"opaque{tag}h"}}}]},
        "additionalModelRequestFields": {"api_key": f"opaque{tag}key", "top_k": 5},
    }


REQUESTS = [
    pytest.param(_openai_mcp, "openai", "https://api.openai.com/v1/responses", id="responses"),
    pytest.param(_openai_mcp, "openai", "https://api.openai.com/v1/chat/completions", id="chat"),
    pytest.param(_shell, "openai", "https://api.openai.com/v1/responses", id="shell"),
    pytest.param(_anthropic_mcp, "anthropic", "https://api.anthropic.com/v1/messages",
                 id="anthropic mcp_servers"),
    pytest.param(_converse, "aws.bedrock", f"{BEDROCK}/anthropic.m/converse",
                 id="converse without boto3"),
    pytest.param(_openai_mcp, "aws.bedrock", f"{BEDROCK}/anthropic.m/invoke", id="invoke_model"),
]


def _record(body: dict[str, Any], system: str = "openai", url: str = "") -> dict[str, Any]:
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


def _gate(root: Path, a: dict[str, Any], b: dict[str, Any]) -> Any:
    one, two = _capsule(root, "run-a", a), _capsule(root, "run-b", b)
    return runner.invoke(app, ["diff", str(one), str(two), "--assert-no-regressions"])


@pytest.mark.parametrize(("make", "system", "url"), REQUESTS)
def test_no_credential_value_is_recorded(make: Any, system: str, url: str) -> None:
    record = _record(make("A"), system, url)

    assert "opaqueA" not in json.dumps(record)
    assert CREDENTIAL_MARKER in json.dumps(record["extensions"][SETTINGS])
    jsonschema.validate(record, CALL_SCHEMA)


@pytest.mark.parametrize(("make", "system", "url"), REQUESTS)
def test_a_rotated_credential_is_not_a_change(
    tmp_path: Path, make: Any, system: str, url: str
) -> None:
    a, b = _record(make("A"), system, url), _record(make("B"), system, url)

    assert _gate(tmp_path, a, b).exit_code == 0


def test_a_rotated_credential_is_not_a_change_when_content_is_withheld(tmp_path: Path) -> None:
    policy = RunContentPolicy(
        retention=ContentRetention.MINIMIZED, key=b"k" * 32, key_id="0123456789ABCDEF"
    )

    def minimized(tag: str) -> dict[str, Any]:
        return apply_content_policy(_record(_openai_mcp(tag)), policy)[0]

    assert _gate(tmp_path, minimized("A"), minimized("B")).exit_code == 0


def test_header_names_and_tool_fields_are_kept() -> None:
    (tool,) = _record(_openai_mcp("A"))["extensions"][SETTINGS]["tools"]

    assert tool["server_label"] == "crm"
    assert tool["server_url"].startswith("https://mcp.example.invalid/sse?token=")
    assert list(tool["headers"]) == ["X-API-Key", "Authorization", "Cookie", "X-Thing"]


def test_a_parameter_named_like_a_credential_keeps_its_declaration() -> None:
    schema = {"type": "object", "properties": {
        "password": {"type": "string", "description": "the user's password"},
        "headers": {"type": "object", "properties": {"accept": {"type": "string"}}},
        "token": {"type": "string", "default": "opaqueAdefault"},
    }, "required": ["password"]}

    masked = mask_request_credentials({"tools": [{"name": "login", "input_schema": schema}]})

    properties = masked["tools"][0]["input_schema"]["properties"]
    assert properties["password"] == schema["properties"]["password"]
    assert properties["headers"] == schema["properties"]["headers"]
    assert properties["token"] == {"type": "string", "default": CREDENTIAL_MARKER}
    assert mask_request_credentials(masked) == masked


def test_the_sdk_hook_records_no_credential(tmp_path: Path) -> None:
    writer = CapsuleWriter(run_id=RUN_ID, base_dir=tmp_path)
    writer.open()
    response = MagicMock(model="m", id="x")
    response.choices = []
    hook = OpenAIHook(writer=writer, parent_span_id="0" * 16)

    hook._intercept(MagicMock(return_value=response), model="m", messages=[], **_openai_mcp("A"))

    assert "opaqueA" not in (writer.capsule_dir / "model-calls.jsonl").read_text()


def test_the_bedrock_extension_records_no_credential() -> None:
    kept = request_extension(_converse("A"))

    assert kept is not None
    assert "opaqueA" not in json.dumps(kept)
    assert kept["additionalModelRequestFields"]["top_k"] == 5


def test_an_older_converse_capsule_with_credentials_does_not_read_as_changed(
    tmp_path: Path,
) -> None:
    def converse(extras: dict[str, Any]) -> dict[str, Any]:
        record = _record({}, "aws.bedrock", f"{BEDROCK}/anthropic.m/converse")
        record["extensions"] = {
            "io.novafabric.api_surface": "aws.bedrock.converse", BEDROCK_REQUEST_EXT: extras,
        }
        return record

    kept = request_extension(_converse("B"))
    assert kept is not None

    assert _gate(tmp_path, converse(_converse("A")), converse(kept)).exit_code == 0


def test_a_token_limit_is_not_taken_for_a_credential() -> None:
    fields = {"max_token": 100, "token_limit": 5, "password": 1234}

    assert mask_request_credentials(fields) == {
        "max_token": 100, "token_limit": 5, "password": CREDENTIAL_MARKER,
    }


@pytest.mark.parametrize(
    "setting",
    [
        pytest.param({"thinking": {"type": "enabled", "budget_tokens": 1024}}, id="thinking"),
        pytest.param({"output_config": {"effort": "low"}}, id="output_config"),
        pytest.param({"mcp_servers": [{"type": "url", "name": "a"}]}, id="mcp_servers"),
        pytest.param({"additionalModelRequestFields": {"top_k": 5}}, id="additional_fields"),
    ],
)
def test_a_setting_turned_on_is_a_change(tmp_path: Path, setting: dict[str, Any]) -> None:
    assert _gate(tmp_path, _record({}), _record(setting)).exit_code == 1
