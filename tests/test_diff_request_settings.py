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
from novafabric.capture.hooks._otel_genai import (
    build_record_envelope,
    extract_request_attributes,
)
from novafabric.capture.secrets import SecretScannerV0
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
    if "max_completion_tokens" in settings:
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

    assert record["extensions"][SETTINGS] == {}


def test_a_recorded_setting_is_masked_like_the_rest_of_the_capsule(tmp_path: Path) -> None:
    secret = "sk-" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8S9t0U1v2W3x4"
    capsule = _capsule(
        tmp_path, "run-a", _record({"tools": [_tool("f", f"use the key {secret}")]})
    )

    SecretScannerV0(capsule_dir=capsule, run_id="run-a").scan_and_redact()

    assert secret not in (capsule / "model-calls.jsonl").read_text()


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
    assert _gate(*changed).exit_code == 1
    assert _gate(*same).exit_code == 0
    report = DiffEngine().compare(*older)
    assert report.has_changes is False
    assert report.request_settings_not_compared == ["settings"]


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
    assert record["extensions"][SETTINGS] == {
        "tools": [_tool("read_file")], "reasoning_effort": "low",
    }
