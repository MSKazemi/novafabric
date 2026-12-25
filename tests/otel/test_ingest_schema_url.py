"""The OTLP ``schemaUrl`` of a span's scope block: named when unknown or missing.

The mapping reads the GenAI names of one semantic-convention version. An export
that states another version, or none, is still imported, and the capsule says so.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from novafabric.otel.genai_ingest import (
    MAX_PRODUCERS,
    SEMCONV_VERSION,
    ingest_otlp_json,
    ingest_otlp_json_by_trace,
    ingest_otlp_protobuf,
    write_ingest_capsule,
)

KNOWN = f"https://opentelemetry.io/schemas/{SEMCONV_VERSION}"
UNSTATED = "otlp.schema_url_missing_spans"
UNKNOWN = "otlp.schema_urls_unknown"


def _span(number: int, trace: int = 1) -> dict[str, Any]:
    return {
        "name": "chat",
        "traceId": f"{trace:032x}",
        "spanId": f"{number:016x}",
        "startTimeUnixNano": "1700000000000000000",
        "endTimeUnixNano": "1700000001000000000",
        "attributes": [
            {"key": "gen_ai.operation.name", "value": {"stringValue": "chat"}},
            {"key": "gen_ai.request.model", "value": {"stringValue": "m-1"}},
        ],
    }


def _export(*blocks: tuple[Any, list[dict[str, Any]]]) -> dict[str, Any]:
    """One resource with a scope block per ``(schemaUrl, spans)``; ``None`` omits the key."""
    scopes = []
    for url, spans in blocks:
        block: dict[str, Any] = {"scope": {"name": "lib", "version": "1"}, "spans": spans}
        if url is not None:
            block["schemaUrl"] = url
        scopes.append(block)
    return {"resourceSpans": [{"scopeSpans": scopes}]}


def _metadata(tmp_path: Path, payload: dict[str, Any]) -> dict[str, str]:
    capsule = write_ingest_capsule(ingest_otlp_json(payload), tmp_path)
    manifest = yaml.safe_load((capsule / "capsule.yaml").read_text(encoding="utf-8"))
    metadata: dict[str, str] = manifest["metadata"]
    return metadata


def test_the_known_schema_version_is_not_named(tmp_path: Path) -> None:
    metadata = _metadata(tmp_path, _export((KNOWN, [_span(1)])))

    assert UNSTATED not in metadata
    assert UNKNOWN not in metadata


@pytest.mark.parametrize("url", [None, "", 7, {"v": "1.30.0"}])
def test_a_schema_version_that_is_not_stated_is_counted(tmp_path: Path, url: Any) -> None:
    payload = _export((url, [_span(1), _span(2)]), (KNOWN, [_span(3)]))

    metadata = _metadata(tmp_path, payload)

    assert metadata[UNSTATED] == "2"
    assert UNKNOWN not in metadata
    assert metadata["otlp.spans_ingested"] == "3"  # named, not refused


def test_an_unknown_schema_version_is_named_once(tmp_path: Path) -> None:
    other = "https://opentelemetry.io/schemas/1.99.0"
    payload = _export((other, [_span(1)]), (other, [_span(2)]), (KNOWN, [_span(3)]))

    metadata = _metadata(tmp_path, payload)

    assert json.loads(metadata[UNKNOWN]) == [other]
    assert UNSTATED not in metadata
    assert metadata["otlp.spans_ingested"] == "3"
    assert "otlp.status_reasons" not in metadata  # the run's status does not change


def test_a_schema_url_on_the_resource_does_not_stand_for_the_spans(tmp_path: Path) -> None:
    payload = _export((None, [_span(1)]))
    payload["resourceSpans"][0]["schemaUrl"] = KNOWN

    assert _metadata(tmp_path, payload)[UNSTATED] == "1"


def test_a_hostile_schema_url_is_bounded_and_escaped(tmp_path: Path) -> None:
    hostile = "x\x1b[31m\n\r\x00\x7f‮é\ud800" + "y" * 1000

    stored = _metadata(tmp_path, _export((hostile, [_span(1)])))[UNKNOWN]

    assert stored.isascii() and stored.isprintable()
    (name,) = json.loads(stored)
    assert len(name) == 256
    assert name.startswith("x\x1b[31m\n")  # the text is kept, escaped


def test_an_oversized_schema_url_is_withheld_and_counted(tmp_path: Path) -> None:
    metadata = _metadata(tmp_path, _export(("z" * 100_000, [_span(1)])))

    assert json.loads(metadata[UNKNOWN]) == ["[withheld: 100000 characters]"]
    assert metadata["otlp.names_withheld"] == "1"


def test_a_secret_in_a_schema_url_is_not_stored(tmp_path: Path) -> None:
    secret = "AKIA" + "IOSFODNN7EXAMPLE"

    metadata = _metadata(tmp_path, _export((f"https://s.invalid/?k={secret}", [_span(1)])))

    assert secret not in metadata[UNKNOWN]


def test_many_unknown_schema_urls_are_bounded(tmp_path: Path) -> None:
    blocks = [(f"https://s.invalid/{i:03d}", [_span(i + 1)]) for i in range(40)]

    listed = json.loads(_metadata(tmp_path, _export(*blocks))[UNKNOWN])

    assert len(listed) == MAX_PRODUCERS
    assert listed[0] == "https://s.invalid/000"
    assert listed[-1] == f"and {40 - (MAX_PRODUCERS - 1)} more"


def test_each_trace_names_only_its_own_schema_urls() -> None:
    first, second = ingest_otlp_json_by_trace(
        _export(("https://s.invalid/a", [_span(1, trace=1)]), (None, [_span(2, trace=2)]))
    )

    assert (first.schema_urls_unknown, first.schema_url_missing_spans) == (
        ["https://s.invalid/a"],
        0,
    )
    assert (second.schema_urls_unknown, second.schema_url_missing_spans) == ([], 1)


def test_the_protobuf_schema_url_is_read() -> None:
    pytest.importorskip("opentelemetry.proto.collector.trace.v1.trace_service_pb2")
    from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
        ExportTraceServiceRequest,
    )

    request = ExportTraceServiceRequest()
    block = request.resource_spans.add().scope_spans.add()
    block.schema_url = "https://s.invalid/pb"
    span = block.spans.add(name="chat", trace_id=b"\x01" * 16, span_id=b"\x02" * 8)
    attribute = span.attributes.add(key="gen_ai.operation.name")
    attribute.value.string_value = "chat"

    result = ingest_otlp_protobuf(request.SerializeToString())

    assert result.schema_urls_unknown == ["https://s.invalid/pb"]


def test_schema_urls_do_not_take_the_search_budget_of_the_records_names() -> None:
    # One budget searches all names of a request. The tool names alone fit in it.
    tools = []
    for number in range(1, 401):
        span = _span(number)
        span["attributes"] = [
            {"key": "gen_ai.operation.name", "value": {"stringValue": "execute_tool"}},
            {"key": "gen_ai.tool.name", "value": {"stringValue": f"tool-{number}-" + "t" * 290}},
        ]
        tools.append(span)
    urls = [(f"https://s.invalid/{i:02d}/" + "u" * 4060, [_span(1000 + i)]) for i in range(15)]

    result = ingest_otlp_json(_export((KNOWN, tools), *urls))

    assert not [t for t in result.tool_calls if t["tool_name"].startswith("[withheld")]
    # The URLs searched last are the ones withheld, and counted.
    assert any(url.startswith("[withheld") for url in result.schema_urls_unknown)
    assert result.names_withheld > 0
