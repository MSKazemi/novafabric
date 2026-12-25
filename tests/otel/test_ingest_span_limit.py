"""One trace export holds at most ``MAX_SPANS`` spans.

Each span costs about a kilobyte once parsed, and an empty one is three bytes on the
wire, so the byte cap on a request does not bound what ingest holds.
"""

from __future__ import annotations

import json
import tracemalloc
from pathlib import Path
from typing import Any

import pytest

from novafabric.otel.genai_ingest import (
    MAX_SPANS,
    OTLPIngestError,
    ingest_otlp_json,
    ingest_otlp_json_by_trace,
    ingest_otlp_protobuf,
    ingest_otlp_protobuf_by_trace,
    parse_otlp_json,
)

KEY = b"k" * 32


def _export(*spans_per_scope: int) -> dict[str, Any]:
    return {
        "resourceSpans": [
            {"scopeSpans": [{"spans": [{}] * count}]} for count in spans_per_scope
        ]
    }


def _field(number: int, payload: bytes) -> bytes:
    """One length-delimited protobuf field."""
    out = bytearray([number << 3 | 2])
    size = len(payload)
    while size > 0x7F:
        out.append(size & 0x7F | 0x80)
        size >>= 7
    out.append(size)
    return bytes(out) + payload


def _wire(*spans_per_scope: int) -> bytes:
    """A binary ``ExportTraceServiceRequest`` of empty spans."""
    return b"".join(
        _field(1, _field(2, _field(2, b"") * count)) for count in spans_per_scope
    )


def test_the_limit_is_far_above_a_real_batch() -> None:
    assert MAX_SPANS == 100_000


@pytest.mark.parametrize("ingest", [ingest_otlp_json, ingest_otlp_json_by_trace])
def test_json_over_the_limit_is_refused(ingest: Any) -> None:
    with pytest.raises(OTLPIngestError, match="more than 100000 spans"):
        ingest(_export(MAX_SPANS + 1), digest_key=KEY)


def test_the_limit_counts_the_whole_export() -> None:
    with pytest.raises(OTLPIngestError, match="more than 100000 spans"):
        parse_otlp_json(_export(MAX_SPANS, 1))


def test_an_export_at_the_limit_is_accepted() -> None:
    assert ingest_otlp_json(_export(2, 1), digest_key=KEY, max_spans=3).spans_seen == 3


def test_a_caller_can_raise_the_limit() -> None:
    result = ingest_otlp_json(_export(MAX_SPANS + 1), digest_key=KEY, max_spans=MAX_SPANS + 1)
    assert result.spans_seen == MAX_SPANS + 1


def test_a_refused_export_holds_no_spans() -> None:
    payload = _export(200_000)
    tracemalloc.start()
    try:
        with pytest.raises(OTLPIngestError):
            ingest_otlp_json(payload, digest_key=KEY)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    # Parsed, these spans were about 200 MB.
    assert peak < 1_000_000


@pytest.mark.parametrize("ingest", [ingest_otlp_protobuf, ingest_otlp_protobuf_by_trace])
def test_protobuf_over_the_limit_is_refused_before_it_is_decoded(ingest: Any) -> None:
    pytest.importorskip("opentelemetry.proto.collector.trace.v1.trace_service_pb2")
    # The last byte does not decode: a decoder that ran would say so instead.
    with pytest.raises(OTLPIngestError, match="more than 3 spans"):
        ingest(_wire(2, 2) + b"\x0f", digest_key=KEY, max_spans=3)


def test_protobuf_at_the_limit_is_accepted() -> None:
    pytest.importorskip("opentelemetry.proto.collector.trace.v1.trace_service_pb2")
    # 200 spans in one scope: the lengths take two bytes.
    result = ingest_otlp_protobuf(_wire(200, 1), digest_key=KEY, max_spans=201)
    assert result.spans_seen == 201


@pytest.mark.parametrize(
    "data",
    [
        pytest.param(b"\x0a\xff", id="truncated-length"),
        pytest.param(b"\x0a\x7f\x00", id="length-past-the-end"),
        pytest.param(b"\x0f", id="no-such-wire-type"),
    ],
)
def test_protobuf_that_does_not_decode_is_still_refused_as_such(data: bytes) -> None:
    pytest.importorskip("opentelemetry.proto.collector.trace.v1.trace_service_pb2")
    with pytest.raises(OTLPIngestError, match="not a decodable"):
        ingest_otlp_protobuf(data, digest_key=KEY)



@pytest.mark.parametrize("split", ["0", "1"])
@pytest.mark.parametrize("content_type", ["application/json", "application/x-protobuf"])
def test_the_route_answers_400_and_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, content_type: str, split: str
) -> None:
    pytest.importorskip("fastapi")
    pytest.importorskip("opentelemetry.proto.collector.trace.v1.trace_service_pb2")
    from fastapi.testclient import TestClient

    from novafabric.serve.app import create_app

    monkeypatch.setenv("NOVA_OTLP_SPLIT_TRACES", split)
    capsules = tmp_path / "runs"
    capsules.mkdir()
    token = "test-token-1234567890abcdef"
    client = TestClient(
        create_app(token=token, capsule_dir=capsules, db_path=tmp_path / "registry.db")
    )
    body = (
        json.dumps(_export(MAX_SPANS + 1)).encode()
        if content_type == "application/json"
        else _wire(MAX_SPANS + 1)
    )
    response = client.post(
        "/api/otlp/v1/traces",
        content=body,
        headers={
            "host": "127.0.0.1:4321",
            "Authorization": f"Bearer {token}",
            "content-type": content_type,
        },
    )
    assert response.status_code == 400, response.text
    assert "more than 100000 spans" in response.json()["detail"]
    assert list(capsules.iterdir()) == []
