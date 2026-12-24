"""Which spans OTLP trace ingest treats as the same trace and the same span.

Three shapes: one trace sent in three requests, two traces in one export, and a
duplicated export. A trace or span id is bytes written as hex, so the case of the
letters does not make it another id.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from novafabric.otel.genai_ingest import (
    GenAIIngestResult,
    ingest_otlp_json,
    ingest_otlp_json_by_trace,
    parse_otlp_json,
    write_ingest_capsule,
)

KEY = b"k" * 32
TRACE = "ab" * 16
OTHER = "cd" * 16
ROOT = "0a" * 8
CHILD = "0b" * 8


def _span(trace_id: str, span_id: str, model: str, parent: str = "") -> dict[str, Any]:
    return {
        "name": f"chat {model}",
        "traceId": trace_id,
        "spanId": span_id,
        "parentSpanId": parent,
        "startTimeUnixNano": "1700000000000000000",
        "endTimeUnixNano": "1700000001000000000",
        "attributes": [
            {"key": "gen_ai.operation.name", "value": {"stringValue": "chat"}},
            {"key": "gen_ai.request.model", "value": {"stringValue": model}},
        ],
    }


def _export(*spans: dict[str, Any]) -> dict[str, Any]:
    return {"resourceSpans": [{"scopeSpans": [{"scope": {"name": "test"}, "spans": list(spans)}]}]}


def _ingest(*spans: dict[str, Any]) -> GenAIIngestResult:
    return ingest_otlp_json(_export(*spans), digest_key=KEY)


def _by_trace(*spans: dict[str, Any]) -> list[GenAIIngestResult]:
    return ingest_otlp_json_by_trace(_export(*spans), digest_key=KEY)


def _models(result: GenAIIngestResult) -> list[str]:
    return [call["gen_ai.request.model"] for call in result.model_calls]


def _lines(capsule: Path, name: str) -> list[dict[str, Any]]:
    return [json.loads(line) for line in (capsule / name).read_text().splitlines()]


def test_one_trace_in_three_requests_is_three_distinct_imports(tmp_path: Path) -> None:
    requests = [
        _span(TRACE, ROOT, "m1"),
        _span(TRACE, CHILD, "m2", parent=ROOT),
        _span(TRACE, "0c" * 8, "m3", parent=ROOT),
    ]
    results = [_ingest(span) for span in requests]

    assert [_models(r) for r in results] == [["m1"], ["m2"], ["m3"]]
    # A later batch says its parent is elsewhere; it is never read as complete.
    assert [r.status_reasons for r in results] == [
        [],
        ["parent_span_missing"],
        ["parent_span_missing"],
    ]
    capsules = [write_ingest_capsule(r, tmp_path) for r in results]
    assert len({c.name for c in capsules}) == 3


def test_two_traces_in_one_export_keep_their_own_spans() -> None:
    spans = [_span(TRACE, ROOT, "m1"), _span(OTHER, ROOT, "m2")]

    whole = _ingest(*spans)
    assert whole.status_reasons == ["multiple_traces"]  # the shared span id is no repeat
    assert [_models(r) for r in _by_trace(*spans)] == [["m1"], ["m2"]]


def test_a_parent_in_another_trace_is_not_a_parent() -> None:
    result = _ingest(_span(TRACE, ROOT, "m1"), _span(OTHER, CHILD, "m2", parent=ROOT))
    assert result.status_reasons == ["multiple_traces", "parent_span_missing"]


def test_a_span_repeated_within_one_export_is_one_call() -> None:
    span = _span(TRACE, ROOT, "m1")
    result = _ingest(span, copy.deepcopy(span), copy.deepcopy(span))
    assert _models(result) == ["m1"]
    assert (result.spans_seen, result.spans_repeated) == (3, 2)
    assert result.status_reasons == []  # a delivery fact; nothing about the run is unknown


@pytest.mark.parametrize(
    "change",
    [
        {"name": "chat other"},
        {"endTimeUnixNano": "1700000002000000000"},
        {"status": {"code": 2}},
        {"events": [{"name": "exception"}]},  # not read by ingest, and still a difference
        {"kind": True},  # equal to 1 in Python
    ],
    ids=["name", "end", "status", "event", "type"],
)
def test_spans_that_share_an_id_and_differ_are_all_kept_and_marked(
    change: dict[str, Any], tmp_path: Path
) -> None:
    first = {**_span(TRACE, ROOT, "m1"), "kind": 1}
    second = {**first, **change}
    result = _ingest(first, second, first, _span(TRACE, CHILD, "m2"))

    assert _models(result) == ["m1", "m1", "m2"]
    assert result.spans_repeated == 1
    assert "duplicate_span_id" in result.status_reasons
    capsule = write_ingest_capsule(result, tmp_path)
    root, shared = _lines(capsule, "trace.jsonl")
    assert (shared["name"], shared["status"]) == ("novafabric.otlp_ingest.shared_span_id", "error")
    assert (shared["parent_span_id"], shared["attributes"]) == (root["span_id"], {"calls": 2})
    assert [c["parent_span_id"] for c in _lines(capsule, "model-calls.jsonl")] == [
        shared["span_id"], shared["span_id"], root["span_id"],
    ]


@pytest.mark.parametrize("trace_id", ["", "0" * 32])
def test_a_repeat_without_a_trace_id_is_kept_and_reported(trace_id: str) -> None:
    """Without a trace id nothing shows that the two are one span."""
    span = _span(trace_id, ROOT, "m1")
    result = _ingest(span, copy.deepcopy(span))
    assert (_models(result), result.spans_repeated) == (["m1", "m1"], 0)
    assert result.status_reasons == ["duplicate_span_id"]


def test_a_repeat_is_counted_in_its_own_trace_when_traces_are_split() -> None:
    one, two = _span(TRACE, ROOT, "m1"), _span(OTHER, ROOT, "m2")
    results = _by_trace(one, two, copy.deepcopy(one))
    assert [(_models(r), r.spans_repeated) for r in results] == [(["m1"], 1), (["m2"], 0)]
    assert [r.status_reasons for r in results] == [[], []]


def test_the_calls_of_two_traces_in_one_capsule_can_be_told_apart(tmp_path: Path) -> None:
    late = _span(OTHER, ROOT, "m2")
    late["startTimeUnixNano"] = "1700000100000000000"
    late["endTimeUnixNano"] = "1700000103000000000"
    result = _ingest(_span(TRACE, ROOT, "m1"), late, _span(TRACE, CHILD, "m3"))
    capsule = write_ingest_capsule(result, tmp_path)

    root, first, second = _lines(capsule, "trace.jsonl")
    assert [s["name"] for s in (first, second)] == ["novafabric.otlp_ingest.trace"] * 2
    assert {s["parent_span_id"] for s in (first, second)} == {root["span_id"]}
    assert [s["attributes"] for s in (first, second)] == [
        {"calls": 2, "trace_number": 1}, {"calls": 1, "trace_number": 2},
    ]
    # Each run's own time; the capsule's covers both and the gap between them.
    assert [s["duration_ms"] for s in (root, first, second)] == [103_000, 1_000, 3_000]
    assert [c["parent_span_id"] for c in _lines(capsule, "model-calls.jsonl")] == [
        first["span_id"], second["span_id"], first["span_id"],
    ]
    manifest = yaml.safe_load((capsule / "capsule.yaml").read_text())
    assert manifest["status"] == "partial"
    assert manifest["metadata"]["otlp.trace_count"] == "2"


def test_one_trace_adds_no_trace_span(tmp_path: Path) -> None:
    capsule = write_ingest_capsule(_ingest(_span(TRACE, ROOT, "m1")), tmp_path)
    assert len(_lines(capsule, "trace.jsonl")) == 1
    manifest = yaml.safe_load((capsule / "capsule.yaml").read_text())
    assert "otlp.trace_count" not in manifest["metadata"]


def test_a_repeated_export_is_a_second_import_and_the_first_is_untouched(
    tmp_path: Path,
) -> None:
    span = _span(TRACE, ROOT, "m1")
    first = write_ingest_capsule(_ingest(span), tmp_path)
    before = {p.name: p.read_bytes() for p in first.iterdir() if p.is_file()}

    second = write_ingest_capsule(_ingest(span), tmp_path)

    assert second != first
    assert {p.name: p.read_bytes() for p in first.iterdir() if p.is_file()} == before


def test_one_trace_written_in_two_hex_cases_is_one_trace() -> None:
    spans = [_span(TRACE, ROOT, "m1"), _span(TRACE.upper(), CHILD, "m2", parent=ROOT.upper())]

    assert _ingest(*spans).status_reasons == []
    [only] = _by_trace(*spans)
    assert _models(only) == ["m1", "m2"]
    assert only.status_reasons == []


def test_a_span_repeated_in_another_hex_case_is_still_a_repeat() -> None:
    result = _ingest(_span(TRACE, ROOT, "m1"), _span(TRACE.upper(), ROOT.upper(), "m1"))
    assert (_models(result), result.spans_repeated) == (["m1"], 1)


def test_parsed_spans_keep_the_ids_as_sent() -> None:
    """Other readers of the parser record ids, so only ingest compares them folded."""
    [span] = parse_otlp_json(_export(_span(TRACE.upper(), ROOT.upper(), "m1")))
    assert (span["trace_id"], span["span_id"]) == (TRACE.upper(), ROOT.upper())


def test_ids_that_are_not_hex_are_not_folded() -> None:
    results = _by_trace(_span("Trace-A", ROOT, "m1"), _span("trace-a", ROOT, "m2"))
    assert [_models(r) for r in results] == [["m1"], ["m2"]]
