"""The Airflow task identity that an OTLP model or tool span carries.

Kept on the call's record as what the sender stated, and only the fields that an
Airflow correlation receipt also holds. The attribute names are those the common.ai
provider 1.3.0 documents; these spans are made by hand, not by Airflow.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from novafabric.capture._record_names import extension_name
from novafabric.otel.genai_ingest import ingest_otlp_json, write_ingest_capsule

KEY = "io.novafabric.airflow"
MODEL = {"gen_ai.operation.name": "chat", "gen_ai.request.model": "m", "gen_ai.system": "openai"}
TOOL = {"gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": "search"}
IDS = {
    "airflow.dag_id": "daily",
    "airflow.dag_run.run_id": "scheduled__2027-01-04T00:00:00+00:00",
    "airflow.task_id": "group.agent",
    "airflow.task_instance.map_index": -1,
    "airflow.task_instance.try_number": 2,
}
KEPT = {
    "dag_id": "daily",
    "dag_run_id": "scheduled__2027-01-04T00:00:00+00:00",
    "task_id": "group.agent",
    "map_index": -1,
    "try_number": 2,
}
#: Matches a secret rule; in two pieces so that no scanner reads it as a leak.
SECRET = "sk-lf-" + "0a1b2c3d-1111-2222-3333-444455556666"


@pytest.fixture(autouse=True)
def _default_level(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("NOVA_CAPTURE_LEVEL", raising=False)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))


def _export(*spans: dict[str, Any]) -> dict[str, Any]:
    made = [
        {
            "name": "call",
            "startTimeUnixNano": "1000000000",
            "endTimeUnixNano": "2000000000",
            "attributes": attributes,
        }
        for attributes in spans
    ]
    return {"resourceSpans": [{"scopeSpans": [{"spans": made}]}]}


def test_model_and_tool_calls_keep_the_task_and_the_try(tmp_path: Path) -> None:
    other = {"airflow.task_instance.id": "0198-x", "airflow.common_ai.durable": True}
    result = ingest_otlp_json(_export({**MODEL, **IDS, **other}, {**TOOL, **IDS, **other}))
    # Not in a receipt, so not kept: listed as before.
    assert result.dropped_keys == sorted(other)

    capsule = write_ingest_capsule(result, tmp_path)
    for name in ("model-calls.jsonl", "tool-calls.jsonl"):
        (line,) = (capsule / name).read_text(encoding="utf-8").splitlines()
        assert json.loads(line)["extensions"] == {KEY: KEPT}
        assert "0198-x" not in line
    assert extension_name(KEY) == f"extensions.{KEY}"


def test_a_span_without_the_identity_gets_no_extension() -> None:
    (call,) = ingest_otlp_json(_export(MODEL)).model_calls
    assert "extensions" not in call


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("airflow.dag_id", ""),
        ("airflow.dag_id", "x" * 251),
        ("airflow.dag_id", {"text": "a prompt"}),
        ("airflow.task_instance.try_number", "2"),
        ("airflow.task_instance.try_number", True),
        ("airflow.task_instance.try_number", -1),
        ("airflow.task_instance.map_index", -2),
        ("airflow.task_instance.map_index", 1.5),
    ],
)
def test_a_value_a_receipt_would_refuse_is_dropped_and_listed(key: str, value: Any) -> None:
    result = ingest_otlp_json(_export({**MODEL, **IDS, key: value}))
    (call,) = result.model_calls
    assert len(call["extensions"][KEY]) == 4
    assert result.dropped_keys == [key]


def test_a_secret_in_a_run_id_is_redacted_before_it_is_kept(tmp_path: Path) -> None:
    ids = {**IDS, "airflow.dag_run.run_id": f"manual {SECRET}"}
    result = ingest_otlp_json(_export({**MODEL, **ids}))
    kept = result.model_calls[0]["extensions"][KEY]
    assert SECRET not in json.dumps(result.model_calls)
    assert kept["dag_run_id"].startswith("manual ")
    assert kept["dag_id"] == "daily"
    capsule = write_ingest_capsule(result, tmp_path)
    assert SECRET not in (capsule / "model-calls.jsonl").read_text(encoding="utf-8")


def test_the_finish_reason_note_is_kept_beside_the_identity() -> None:
    attributes = {**MODEL, **IDS, "gen_ai.response.finish_reasons": ["tool_call"]}
    (call,) = ingest_otlp_json(_export(attributes)).model_calls
    assert set(call["extensions"]) == {KEY, "io.novafabric.provider_finish_reasons"}
