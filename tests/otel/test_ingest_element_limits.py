"""One trace export holds at most ``MAX_ELEMENTS`` list items.

Spans are not the only thing that is small on the wire and large once parsed: an empty
event, attribute, link, array value or resource or scope block is two bytes in protobuf.
"""

from __future__ import annotations

from typing import Any

import pytest

from novafabric.otel.genai_ingest import (
    MAX_ELEMENTS,
    OTLPIngestError,
    ingest_otlp_json,
    ingest_otlp_json_by_trace,
    ingest_otlp_protobuf,
    ingest_otlp_protobuf_by_trace,
)

KEY = b"k" * 32
REFUSAL = "more than 1000000 elements"


def _field(number: int, payload: bytes) -> bytes:
    """One length-delimited protobuf field."""
    out = bytearray([number << 3 | 2])
    size = len(payload)
    while size > 0x7F:
        out.append(size & 0x7F | 0x80)
        size >>= 7
    out.append(size)
    return bytes(out) + payload


def _request(scope_spans: bytes = b"", resource: bytes = b"") -> bytes:
    return _field(1, resource + scope_spans)


def _span(body: bytes) -> bytes:
    return _request(_field(2, _field(2, body)))


def _value(array: bytes) -> bytes:
    """A span attribute whose value is an array of *array* values."""
    return _span(_field(9, _field(2, _field(5, array))))


# Field numbers are those of opentelemetry-proto's trace messages.
WIRE = {
    "resource-blocks": lambda n: _field(1, b"") * n,
    "scope-blocks": lambda n: _request(_field(2, b"") * n),
    "resource-attributes": lambda n: _request(resource=_field(1, _field(1, b"") * n)),
    "scope-attributes": lambda n: _request(_field(2, _field(1, _field(3, b"") * n))),
    "attributes": lambda n: _span(_field(9, b"") * n),
    "events": lambda n: _span(_field(11, b"") * n),
    "event-attributes": lambda n: _span(_field(11, _field(3, b"") * n)),
    "links": lambda n: _span(_field(13, b"") * n),
    "link-attributes": lambda n: _span(_field(13, _field(4, b"") * n)),
    "array-values": lambda n: _value(_field(1, b"") * n),
    "kvlist-values": lambda n: _span(_field(9, _field(2, _field(6, _field(1, b"") * n)))),
}


def _json_span(**fields: Any) -> dict[str, Any]:
    return {"resourceSpans": [{"scopeSpans": [{"spans": [fields]}]}]}


JSON = {
    "resource-blocks": lambda n: {"resourceSpans": [{}] * n},
    "scope-blocks": lambda n: {"resourceSpans": [{"scopeSpans": [{}] * n}]},
    "resource-attributes": lambda n: {"resourceSpans": [{"resource": {"attributes": [{}] * n}}]},
    "attributes": lambda n: _json_span(attributes=[{}] * n),
    "events": lambda n: _json_span(events=[{}] * n),
    "links": lambda n: _json_span(links=[{}] * n),
    "array-values": lambda n: _json_span(
        attributes=[{"key": "a", "value": {"arrayValue": {"values": [{}] * n}}}]
    ),
}


def test_the_limit_is_far_above_a_real_batch() -> None:
    assert MAX_ELEMENTS == 1_000_000


@pytest.mark.parametrize("shape", sorted(WIRE))
def test_protobuf_over_the_limit_is_refused_before_it_is_decoded(
    monkeypatch: pytest.MonkeyPatch, shape: str
) -> None:
    pytest.importorskip("opentelemetry.proto")
    from google.protobuf import json_format

    def decoded(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("decoded")

    monkeypatch.setattr(json_format, "MessageToDict", decoded)
    with pytest.raises(OTLPIngestError, match="more than 50 elements"):
        ingest_otlp_protobuf(WIRE[shape](51), digest_key=KEY, max_elements=50)


@pytest.mark.parametrize("shape", sorted(WIRE))
def test_protobuf_under_the_limit_is_decoded(shape: str) -> None:
    pytest.importorskip("opentelemetry.proto")
    ingest_otlp_protobuf(WIRE[shape](40), digest_key=KEY, max_elements=50)


@pytest.mark.parametrize("shape", sorted(JSON))
@pytest.mark.parametrize("ingest", [ingest_otlp_json, ingest_otlp_json_by_trace])
def test_json_over_the_limit_is_refused(ingest: Any, shape: str) -> None:
    with pytest.raises(OTLPIngestError, match="more than 50 elements"):
        ingest(JSON[shape](51), digest_key=KEY, max_elements=50)


@pytest.mark.parametrize("ingest", [ingest_otlp_protobuf, ingest_otlp_protobuf_by_trace])
def test_the_default_holds_for_both_protobuf_functions(ingest: Any) -> None:
    pytest.importorskip("opentelemetry.proto")
    with pytest.raises(OTLPIngestError, match=REFUSAL):
        ingest(WIRE["events"](MAX_ELEMENTS), digest_key=KEY)


def test_the_count_is_of_the_whole_export() -> None:
    # Two blocks, two scopes, two spans and two events each: no one list is over 4.
    one = {"scopeSpans": [{"spans": [{"events": [{}, {}]}]}]}
    payload = {"resourceSpans": [one, one]}
    with pytest.raises(OTLPIngestError, match="more than 9 elements"):
        ingest_otlp_json(payload, digest_key=KEY, max_elements=9)
    assert ingest_otlp_json(payload, digest_key=KEY, max_elements=10).spans_seen == 2
