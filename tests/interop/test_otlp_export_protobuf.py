"""The protobuf form of the OTLP export, against a local fake receiver only."""

# ruff: noqa: F811 -- the imported fixture is named again by each test that takes it

from __future__ import annotations

import hashlib
import sys
from pathlib import Path

import pytest

pytest.importorskip("opentelemetry.proto")

from google.protobuf import json_format  # noqa: E402
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (  # noqa: E402
    ExportTracePartialSuccess,
    ExportTraceServiceRequest,
    ExportTraceServiceResponse,
)

from novafabric.interop.otlp_delivery import deliver_capsule  # noqa: E402
from novafabric.interop.otlp_export import (  # noqa: E402
    OtlpExportError,
    build_trace_request,
    export_capsule,
)

from .test_otlp_export import CONTENT, Receiver, _capsule, receiver  # noqa: E402, F401

PROTOBUF = {"content-type": "application/x-protobuf"}


def _accepted(receiver: Receiver) -> None:
    receiver.body = b""
    receiver.reply_headers = dict(PROTOBUF)


def test_sends_the_same_request_in_binary(tmp_path: Path, receiver: Receiver) -> None:
    capsule = _capsule(tmp_path)
    _accepted(receiver)

    result = export_capsule(capsule, receiver.url, encoding="protobuf")

    assert result.status == "accepted"
    ((_path, headers, body),) = receiver.requests
    assert headers["content-type"] == "application/x-protobuf"
    assert not any(text.encode() in body for text in CONTENT)
    sent = ExportTraceServiceRequest.FromString(body).resource_spans[0].scope_spans[0].spans
    planned = build_trace_request(capsule)["resourceSpans"][0]["scopeSpans"][0]["spans"]
    assert [s.span_id.hex() for s in sent] == [s["spanId"] for s in planned]
    assert [s.trace_id.hex() for s in sent] == [s["traceId"] for s in planned]
    assert [s.parent_span_id.hex() for s in sent] == [s.get("parentSpanId", "") for s in planned]
    assert [s.name for s in sent] == [s["name"] for s in planned]
    assert len(sent) == result.spans_sent
    # The JSON form of the message is the request itself, ids aside.
    first = json_format.MessageToDict(sent[0])
    assert first["startTimeUnixNano"] == planned[0]["startTimeUnixNano"]


def test_a_partial_success_is_read_from_the_binary_reply(
    tmp_path: Path, receiver: Receiver
) -> None:
    receiver.reply_headers = dict(PROTOBUF)
    receiver.body = ExportTraceServiceResponse(
        partial_success=ExportTracePartialSuccess(rejected_spans=2)
    ).SerializeToString()

    result = export_capsule(_capsule(tmp_path), receiver.url, encoding="protobuf")

    assert (result.status, result.rejected_spans) == ("partial", 2)


@pytest.mark.parametrize(
    ("headers", "body"),
    [
        ({}, b""),
        ({"content-type": "text/html"}, b""),
        ({"content-type": "application/json"}, b"{}"),
        (PROTOBUF, b"\xff\xff\xff"),
    ],
)
def test_a_reply_that_is_not_an_otlp_answer_is_unconfirmed(
    tmp_path: Path, receiver: Receiver, headers: dict[str, str], body: bytes
) -> None:
    receiver.reply_headers = dict(headers)
    receiver.body = body

    result = export_capsule(_capsule(tmp_path), receiver.url, encoding="protobuf")

    assert result.status == "unconfirmed"


def test_delivery_keeps_the_encoding_and_hashes_the_bytes_it_sent(
    tmp_path: Path, receiver: Receiver
) -> None:
    _accepted(receiver)

    result = deliver_capsule(
        _capsule(tmp_path),
        receiver.url,
        allowed_hosts=["127.0.0.1"],
        receipt_dir=tmp_path / "receipts",
        encoding="protobuf",
    )

    assert result.status == "accepted"
    ((_path, headers, body),) = receiver.requests
    assert headers["content-type"] == "application/x-protobuf"
    assert result.receipt_path is not None
    assert hashlib.sha256(body).hexdigest() in result.receipt_path.read_text()


def test_an_unknown_encoding_is_refused_before_anything_is_sent(
    tmp_path: Path, receiver: Receiver
) -> None:
    with pytest.raises(OtlpExportError, match="json"):
        export_capsule(_capsule(tmp_path), receiver.url, encoding="grpc")  # type: ignore[arg-type]

    assert receiver.requests == []


def test_protobuf_without_the_extra_names_it_and_sends_nothing(
    tmp_path: Path, receiver: Receiver, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = "opentelemetry.proto.collector.trace.v1.trace_service_pb2"
    monkeypatch.setitem(sys.modules, module, None)

    with pytest.raises(OtlpExportError, match=r"novafabric\[otlp\]"):
        export_capsule(_capsule(tmp_path), receiver.url, encoding="protobuf")

    assert receiver.requests == []
