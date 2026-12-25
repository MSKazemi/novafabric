"""OTLP ingest on malformed, oversized, duplicated and partial input."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from novafabric.otel import logs_ingest
from novafabric.otel.genai_ingest import GenAIIngestResult, ingest_otlp_json
from novafabric.serve.app import create_app

_KEY = b"k" * 32
_TRACE = "1" * 32
_LONE = "cut \ud83d"  # an exporter that cut a string inside a surrogate pair
_TOKEN = "ingest-" + "test-token"


def _span(attrs: dict[str, Any] | None = None, **fields: Any) -> dict[str, Any]:
    attrs = {"gen_ai.request.model": {"stringValue": "m"}} if attrs is None else attrs
    span: dict[str, Any] = {
        "traceId": _TRACE,
        "spanId": "a" * 16,
        "name": "chat",
        "startTimeUnixNano": "1700000000000000000",
        "endTimeUnixNano": "1700000001000000000",
        "attributes": [{"key": k, "value": v} for k, v in attrs.items()],
    }
    return {**span, **fields}


def _payload(*spans: dict[str, Any]) -> dict[str, Any]:
    return {"resourceSpans": [{"scopeSpans": [{"scope": {"name": "test"}, "spans": list(spans)}]}]}


def _ingest(*spans: dict[str, Any]) -> GenAIIngestResult:
    return ingest_otlp_json(_payload(*spans), digest_key=_KEY)


def test_a_null_parent_span_id_is_a_root_span() -> None:
    assert _ingest(_span(parentSpanId=None)).status_reasons == []


def test_null_trace_and_span_ids_are_not_one_repeated_id() -> None:
    ids: dict[str, Any] = {"traceId": None, "spanId": None}
    assert _ingest(_span(**ids), _span(**ids)).status_reasons == []


def test_a_null_status_message_and_name_are_empty_not_the_text_none() -> None:
    span = _span({"gen_ai.tool.name": {"stringValue": "t"}}, name=None)
    span["status"] = {"code": 2, "message": None}
    result = ingest_otlp_json(_payload(span), digest_key=_KEY, content="full")
    (call,) = result.tool_calls
    assert call["error"]["message"] == "span reported STATUS_CODE_ERROR"
    assert "status_message" not in call


def test_null_span_lists_are_empty_not_a_rejected_export() -> None:
    payload = _payload(_span())
    payload["resourceSpans"].append({"scopeSpans": None})
    payload["resourceSpans"].append({"scopeSpans": [{"spans": None}]})
    assert len(ingest_otlp_json(payload, digest_key=_KEY).model_calls) == 1


@pytest.mark.parametrize("end", ["9" * 25, str(10**30)])
def test_an_unrepresentable_end_time_gives_no_duration(end: str) -> None:
    (call,) = _ingest(_span(endTimeUnixNano=end)).model_calls
    assert "duration_ms" not in call
    assert call["status"] == "partial"


def test_a_token_count_past_64_bits_is_not_recorded_as_usage() -> None:
    result = _ingest(
        _span(
            {
                "gen_ai.request.model": {"stringValue": "m"},
                "gen_ai.usage.input_tokens": {"intValue": "1" + "0" * 30},
                "gen_ai.usage.output_tokens": {"intValue": "7"},
            }
        )
    )
    (call,) = result.model_calls
    assert "gen_ai.usage.input_tokens" not in call
    assert call["gen_ai.usage.output_tokens"] == 7


def test_a_span_with_a_guardrail_and_a_call_record_is_counted_once() -> None:
    result = _ingest(
        _span(
            {"gen_ai.request.model": {"stringValue": "m"}, "rail.stop": {"boolValue": True}},
            name="guardrails.rail",
        )
    )
    assert (len(result.guardrail_events), len(result.model_calls)) == (1, 1)
    assert (result.spans_seen, result.genai_spans) == (1, 1)


def test_many_attribute_keys_are_listed_in_linear_time(monkeypatch: pytest.MonkeyPatch) -> None:
    """The key lists once compared each new key with every key already listed."""
    comparisons = 0

    class Counted(str):
        def __eq__(self, other: object) -> bool:
            nonlocal comparisons
            comparisons += 1
            return str.__eq__(self, other)

        __hash__ = str.__hash__

    from novafabric.otel import genai_ingest

    count = 2000
    spans = genai_ingest._parse_export(
        _payload(_span({"gen_ai.request.model": {"stringValue": "m"}}))
    )
    spans[0]["attributes"].update({Counted(f"x.{i}"): 1 for i in range(count)})
    monkeypatch.setattr(genai_ingest, "_parse_export", lambda *_: spans)
    result = ingest_otlp_json({}, digest_key=_KEY)
    assert len(result.dropped_keys) == count
    assert comparisons < count * 50


@pytest.mark.parametrize(
    "attrs",
    [
        # Vercel AI SDK 7.1.18 ``LegacyOpenTelemetry``: the tool span, and the
        # model span that asked for the call.
        {"ai.toolCall.name": {"stringValue": "t"}, "ai.toolCall.id": {"stringValue": "c1"}},
        {
            "gen_ai.request.model": {"stringValue": "m"},
            "ai.response.toolCalls": {"stringValue": '[{"toolCallId":"c1","toolName":"t"}]'},
        },
    ],
    ids=["tool-span", "model-request"],
)
def test_a_tool_call_no_record_carries_keeps_the_run_partial(attrs: dict[str, Any]) -> None:
    model = _span(spanId="b" * 16)
    result = _ingest(model, _span(attrs))
    assert result.tool_calls == []
    assert result.status_reasons == ["tool_call_not_recorded"]


@pytest.fixture
def capsules(tmp_path: Path) -> Path:
    base = tmp_path / "runs"
    base.mkdir()
    return base


@pytest.fixture
def client(capsules: Path, tmp_path: Path) -> TestClient:
    app = create_app(token=_TOKEN, capsule_dir=capsules, db_path=tmp_path / "registry.db")
    return TestClient(app, base_url="http://127.0.0.1", raise_server_exceptions=False)


def _post(client: TestClient, path: str, payload: dict[str, Any]) -> Any:
    # json.dumps escapes a lone surrogate, as an exporter's encoder would send it.
    return client.post(
        path,
        content=json.dumps(payload),
        headers={"Authorization": f"Bearer {_TOKEN}", "Content-Type": "application/json"},
    )


@pytest.mark.parametrize("value", [{"intValue": "1"}, {"stringValue": "v"}])
def test_an_unpaired_surrogate_in_a_key_is_not_a_500_after_the_write(
    client: TestClient, capsules: Path, value: dict[str, str]
) -> None:
    """A 500 after the capsule was written made the exporter send it again."""
    attrs = {"gen_ai.request.model": {"stringValue": "m"}, "gen_ai.\ud83d": value}
    response = _post(client, "/api/otlp/v1/traces", _payload(_span(attrs)))
    assert response.status_code == 200, response.text
    assert len(list(capsules.iterdir())) == 1


def test_an_unpaired_surrogate_in_a_tool_name_keeps_the_derived_files(
    client: TestClient, capsules: Path
) -> None:
    attrs = {"gen_ai.tool.name": {"stringValue": _LONE}}
    response = _post(client, "/api/otlp/v1/traces", _payload(_span(attrs)))
    assert response.status_code == 200, response.text
    (capsule,) = capsules.iterdir()
    assert (capsule / "replayability.json").is_file()
    (record,) = (capsule / "tool-calls.jsonl").read_text().splitlines()
    assert json.loads(record)["tool_name"] == "cut \ufffd"


# ── logs ─────────────────────────────────────────────────────────────────────


def _logs(*records: dict[str, Any]) -> dict[str, Any]:
    return {"resourceLogs": [{"scopeLogs": [{"logRecords": list(records)}]}]}


def _record(body: str) -> dict[str, Any]:
    return {"traceId": _TRACE, "body": {"stringValue": body}}


def _store(store: Path, payload: dict[str, Any]) -> dict[str, Any]:
    return logs_ingest.ingest_otlp_logs_body(
        json.dumps(payload).encode(), "application/json", store_dir=store
    )


def test_an_unpaired_surrogate_in_one_log_body_keeps_the_batch(tmp_path: Path) -> None:
    record = {**_record(_LONE), "severityText": _LONE, "eventName": _LONE}
    response = _store(tmp_path, _logs(record, _record("ok")))
    assert response["records_stored"] == 2
    first, _ = logs_ingest.read_log_records(tmp_path, trace_id=_TRACE)
    assert first["severity_text"] == first["event_name"] == "cut \ufffd"


@pytest.mark.parametrize(
    "payload",
    [
        {"resourceLogs": [{"scopeLogs": 5}]},
        {"resourceLogs": [{"scopeLogs": [{"logRecords": 5}]}]},
    ],
)
def test_a_log_list_that_is_not_a_list_is_a_400(
    client: TestClient, payload: dict[str, Any]
) -> None:
    response = _post(client, "/api/otlp/v1/logs", payload)
    assert response.status_code == 400, response.text


def test_a_torn_last_line_does_not_swallow_the_next_record(tmp_path: Path) -> None:
    (tmp_path / "traces").mkdir()
    (tmp_path / "traces" / f"{_TRACE}.jsonl").write_text('{"torn')
    assert _store(tmp_path, _logs(_record("after")))["records_stored"] == 1
    assert len(logs_ingest.read_log_records(tmp_path, trace_id=_TRACE)) == 1


def test_a_short_write_does_not_report_records_it_did_not_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_write = os.write
    monkeypatch.setattr(os, "write", lambda fd, data: real_write(fd, bytes(data[:40])))
    response = _store(tmp_path, _logs(_record("a"), _record("b")))
    monkeypatch.undo()
    assert response["records_stored"] == 2
    assert len(logs_ingest.read_log_records(tmp_path, trace_id=_TRACE)) == 2
