"""The MLflow trace that an imported model or tool call belongs to.

Kept on the call's record as what the sender stated. The two exports were recorded from
MLflow 3.19.0; the default one, which yields no calls, shows how MLflow writes its own trace
id. The other spans are made by hand.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from novafabric.capture._record_names import extension_name
from novafabric.otel.genai_ingest import (
    GenAIIngestResult,
    ingest_otlp_json,
    ingest_otlp_json_by_trace,
    ingest_otlp_protobuf,
    parse_otlp_protobuf,
    write_ingest_capsule,
)

ROOT = Path(__file__).parents[2]
FIXTURES = ROOT / "tests" / "fixtures" / "otlp" / "mlflow"
KEY = "io.novafabric.mlflow"
STATED, EXPERIMENT = "mlflow.traceRequestId", "mlflow.experimentId"
MODEL = {"gen_ai.operation.name": "chat", "gen_ai.request.model": "m", "gen_ai.system": "openai"}
TOOL = {"gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": "search"}
CHAIN = {"gen_ai.operation.name": "CHAIN"}
ONE, TWO = "0af7651916cd43dd8448eb211c80319c", "1bf7651916cd43dd8448eb211c80319d"


@pytest.fixture(autouse=True)
def _default_level(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("NOVA_CAPTURE_LEVEL", raising=False)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))


def _export(
    *spans: tuple[str, dict[str, Any]], scope: str = "mlflow.tracing.provider"
) -> dict[str, Any]:
    made = [
        {
            "name": "call",
            "traceId": trace_id,
            "spanId": f"{number:016x}",
            "startTimeUnixNano": "1000000000",
            "endTimeUnixNano": "2000000000",
            "attributes": attributes,
        }
        for number, (trace_id, attributes) in enumerate(spans, 1)
    ]
    return {"resourceSpans": [{"scopeSpans": [{"scope": {"name": scope}, "spans": made}]}]}


def _kept(result: GenAIIngestResult) -> list[Any]:
    calls = result.model_calls + result.tool_calls
    return [call.get("extensions", {}).get(KEY) for call in calls]


def _recorded() -> GenAIIngestResult:
    pytest.importorskip("opentelemetry.proto")
    return ingest_otlp_protobuf((FIXTURES / "genai-semconv.pb").read_bytes())


def test_the_calls_of_a_recorded_export_name_their_mlflow_trace(tmp_path: Path) -> None:
    result = _recorded()
    spans = parse_otlp_protobuf((FIXTURES / "genai-semconv.pb").read_bytes())
    wanted = {"trace_id": "tr-" + spans[0]["trace_id"]}
    assert _kept(result) == [wanted, wanted]

    # Through the secret scan that every capsule passes when it is finished.
    capsule = write_ingest_capsule(result, tmp_path)
    for name in ("model-calls.jsonl", "tool-calls.jsonl"):
        (line,) = (capsule / name).read_text(encoding="utf-8").splitlines()
        assert json.loads(line)["extensions"] == {KEY: wanted}
    assert extension_name(KEY) == f"extensions.{KEY}"


def test_mlflow_makes_its_trace_id_from_the_otlp_one() -> None:
    """What the calls above rely on: MLflow's own export states both."""
    pytest.importorskip("opentelemetry.proto")
    spans = parse_otlp_protobuf((FIXTURES / "mlflow-default.pb").read_bytes())
    assert len(spans) == 5
    for span in spans:
        assert json.loads(span["attributes"][STATED]) == "tr-" + span["trace_id"]


def test_each_call_of_a_mixed_export_names_its_own_trace() -> None:
    export = _export((ONE, MODEL), (TWO.upper(), MODEL), (ONE, TOOL))
    one, two = {"trace_id": f"tr-{ONE}"}, {"trace_id": f"tr-{TWO}"}
    assert _kept(ingest_otlp_json(export)) == [one, two, one]
    assert [_kept(result) for result in ingest_otlp_json_by_trace(export)] == [[one, one], [two]]


def test_the_experiment_on_the_root_span_is_kept_for_the_calls_of_that_trace() -> None:
    # MLflow writes the attribute on a root span only, and as JSON text. Made by hand: MLflow
    # 3.19.0 takes it out of an export with GenAI attributes.
    root = {**CHAIN, EXPERIMENT: '"271828182845904523"'}
    kept = _kept(ingest_otlp_json(_export((ONE, root), (ONE, MODEL), (TWO, TOOL))))
    assert kept == [
        {"trace_id": f"tr-{ONE}", "experiment_id": "271828182845904523"},
        {"trace_id": f"tr-{TWO}"},
    ]


def test_ids_that_were_kept_are_not_listed_as_dropped() -> None:
    attributes = {**MODEL, STATED: f'"tr-{TWO}"', EXPERIMENT: "7", "mlflow.spanType": '"LLM"'}
    # The id MLflow states is the one it is found under, so it goes before the OTLP one.
    result = ingest_otlp_json(_export((ONE, attributes), scope="another.scope"))
    assert _kept(result) == [{"trace_id": f"tr-{TWO}", "experiment_id": "7"}]
    assert result.dropped_keys == ["mlflow.spanType"]


def test_spans_that_mlflow_did_not_make_name_no_mlflow_trace() -> None:
    result = ingest_otlp_json(_export((ONE, MODEL), (ONE, TOOL), scope="openlit"))
    assert _kept(result) == [None, None]
    assert "extensions" not in result.model_calls[0]


@pytest.mark.parametrize("trace_id", ["", "0" * 32, ONE[:-1], ONE + "0", "not-an-id"])
def test_an_unusable_otlp_trace_id_is_not_kept(trace_id: str) -> None:
    assert _kept(ingest_otlp_json(_export((trace_id, MODEL)))) == [None]


@pytest.mark.parametrize(
    "stated",
    [
        "",
        f'"tr-{ONE}',
        f"tr-{ONE}0",
        f"tr-{ONE[:-1]}",
        f"tr-{ONE.upper()}",
        "tr-" + "0" * 32,
        f'"trace:/catalog.schema/{ONE}"',
        "a prompt",
        {"text": "a prompt"},
        17,
    ],
)
def test_a_stated_trace_id_of_another_form_is_dropped_whole_and_listed(stated: Any) -> None:
    result = ingest_otlp_json(_export((ONE, {**MODEL, STATED: stated, EXPERIMENT: "7"})))
    assert _kept(result) == [None]
    assert result.dropped_keys == [EXPERIMENT, STATED]


@pytest.mark.parametrize("experiment", ["", "my experiment", "1" * 33, "-1", '"7', 7, ["7"]])
def test_an_experiment_id_of_another_form_is_dropped_whole_and_listed(experiment: Any) -> None:
    result = ingest_otlp_json(_export((ONE, {**MODEL, EXPERIMENT: experiment})))
    assert _kept(result) == [{"trace_id": f"tr-{ONE}"}]
    assert result.dropped_keys == [EXPERIMENT]


def test_two_answers_for_one_trace_are_no_answer() -> None:
    spans = [(ONE, {**MODEL, STATED: f"tr-{ONE}", EXPERIMENT: e}) for e in ("7", "8")]
    assert _kept(ingest_otlp_json(_export(*spans))) == [{"trace_id": f"tr-{ONE}"}] * 2
    spans = [(ONE, {**MODEL, STATED: f"tr-{t}"}) for t in (ONE, TWO)]
    assert _kept(ingest_otlp_json(_export(*spans))) == [None, None]


def test_the_airflow_task_is_kept_beside_the_mlflow_trace() -> None:
    (call,) = ingest_otlp_json(_export((ONE, {**MODEL, "airflow.dag_id": "daily"}))).model_calls
    assert call["extensions"] == {
        KEY: {"trace_id": f"tr-{ONE}"},
        "io.novafabric.airflow": {"dag_id": "daily"},
    }


def test_the_guides_script_finds_a_trace_that_was_imported_twice(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    guide = (ROOT / "docs" / "integrations" / "mlflow.md").read_text(encoding="utf-8")
    section = guide.partition("### Which trace a capsule came from")[2]
    section = section.partition("\n## ")[0].partition("\n#### ")[0]  # its own script only
    (script,) = re.findall(r"```python\n(.*?)```", section, re.S)
    assert script.count("CAPSULE_DIRECTORY") == 1

    twice = sorted(write_ingest_capsule(_recorded(), tmp_path).name for _ in range(2))
    once = write_ingest_capsule(ingest_otlp_json(_export((ONE, TOOL))), tmp_path).name
    write_ingest_capsule(ingest_otlp_json(_export((ONE, MODEL), scope="openlit")), tmp_path)
    # A stopped writer leaves the last line cut, here inside a two-byte character.
    with (tmp_path / once / "model-calls.jsonl").open("ab") as calls:
        calls.write('{"extensions": {"city": "Z\u00fc'.encode()[:-1])
    exec(script.replace("CAPSULE_DIRECTORY", str(tmp_path)), {})  # noqa: S102 -- our own guide

    (recorded,) = {kept["trace_id"] for kept in _kept(_recorded())}
    assert sorted(capsys.readouterr().out.splitlines()) == sorted(
        [f"{recorded} {twice}", f"tr-{ONE} {[once]}", "skipped 1 unreadable lines"]
    )
