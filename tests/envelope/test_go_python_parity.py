"""Python does with an event what the Go collector does with the same event.

``envelope_parity_cases.json`` holds the inputs; ``collector/pkg/envelope/parity_test.go``
reads the same file.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from novafabric.envelope import (
    EventEnvelope,
    EventEnvelopeValidationError,
    from_cloudevents,
    to_cloudevents,
    validate_event,
)

_ROOT = Path(__file__).parents[2]
_CASES: dict[str, Any] = json.loads(
    (_ROOT / "collector/pkg/envelope/testdata/envelope_parity_cases.json").read_text(
        encoding="utf-8"
    )
)
_RUN = "01ARZ3NDEKTSV4RRFFQ69G5FAV"


def _event(attributes: dict[str, Any]) -> dict[str, Any]:
    return {
        "specversion": "1.0",
        "id": _RUN,
        "source": "nova://agent/a",
        "type": "RunStarted",
        "time": "2026-12-24T05:00:00Z",
        "datacontenttype": "application/json",
        "traceparent": f"00-{'a' * 32}-{'b' * 16}-01",
        "novarunglobal": _RUN,
        "novarun": _RUN,
        **attributes,
    }


def _envelope(**fields: Any) -> dict[str, Any]:
    return {
        "envelope_version": "1",
        "schema_version": "event-envelope/1",
        "event_id": _RUN,
        "global_run_id": _RUN,
        "run_id": _RUN,
        "parent_run_id": None,
        "event_type": "RunStarted",
        "trace_id": "a" * 32,
        "span_id": "b" * 16,
        "agent_id": "a",
        "cluster_id": None,
        "tenant_id": None,
        "started_at": "2026-12-24T05:00:00Z",
        **fields,
    }


def _through_json(envelope: EventEnvelope) -> EventEnvelope:
    return EventEnvelope(**json.loads(json.dumps(envelope.to_wire())))


@pytest.mark.parametrize("case", _CASES["cloudevent_attributes"], ids=lambda case: case["name"])
def test_cloudevent_attributes_survive(case: dict[str, Any]) -> None:
    envelope = from_cloudevents(_event(case["attributes"]))

    assert envelope.to_wire()["cloudevents_extensions"] == case["kept"]
    for sender in (envelope, _through_json(envelope)):
        written = to_cloudevents(sender)
        sent = {name: written[name] for name in case["attributes"] if name in written}
        assert sent == case["kept"]


def test_the_stash_sets_no_attribute_of_the_envelope() -> None:
    case = _CASES["stash_cannot_set"]
    without = to_cloudevents(EventEnvelope(**_envelope()))

    written = to_cloudevents(
        EventEnvelope(**_envelope(cloudevents_extensions=case["cloudevents_extensions"]))
    )

    assert written == {**without, **case["written"]}


@pytest.mark.parametrize("case", _CASES["unknown_fields"], ids=lambda case: case["name"])
def test_unknown_envelope_fields_survive(case: dict[str, str]) -> None:
    received = _envelope(**json.loads(case["fields"]))

    wire = json.loads(json.dumps(_through_json(EventEnvelope(**received)).to_wire()))

    assert {name: wire[name] for name in received} == received


@pytest.mark.parametrize("case", _CASES["started_at"], ids=lambda case: case["text"])
def test_started_at_keeps_its_text(case: dict[str, str]) -> None:
    envelope = EventEnvelope(**_envelope(started_at=case["text"]))

    assert _through_json(envelope).started_at == case["text"]
    assert from_cloudevents(to_cloudevents(envelope)).started_at == case["text"]


#: No RFC 3339 times either, but Go's ``time`` package reads them.
_GO_IS_LAXER = [
    "2026-12-24T5:00:00Z",
    "2026-12-24T05:00:00,5Z",
    "2026-12-24T05:00:00+24:00",
    "2026-12-24T05:00:00+05:60",
]


@pytest.mark.parametrize("text", _CASES["started_at_refused"] + _GO_IS_LAXER, ids=ascii)
def test_a_text_that_is_no_time_is_refused(text: str) -> None:
    with pytest.raises(ValueError, match="started_at"):
        EventEnvelope(**_envelope(started_at=text))
    with pytest.raises(EventEnvelopeValidationError) as refused:
        validate_event(_envelope(started_at=text))
    assert refused.value.path == "started_at"


@pytest.mark.parametrize("case", _CASES["started_at"], ids=lambda case: case["text"])
def test_the_schema_check_takes_the_same_times(case: dict[str, str]) -> None:
    validate_event(_envelope(started_at=case["text"]))
