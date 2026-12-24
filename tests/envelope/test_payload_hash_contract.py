"""``payload_hash`` covers the payload's value, so it survives a writer that changes the bytes.

``payload_hash_cases.json`` holds each payload as received and as the Go collector writes it
again; ``collector/pkg/envelope/payload_hash_test.go`` checks that Go writes that text.
"""

from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from novafabric.envelope import EventEnvelope, from_cloudevents, to_cloudevents

_ROOT = Path(__file__).parents[2]
_CORPUS = _ROOT / "schemas/event-envelope-v1/corpus"
_CASES: list[dict[str, str]] = json.loads(
    (_ROOT / "collector/pkg/envelope/testdata/payload_hash_cases.json").read_text(encoding="utf-8")
)
_RUN = "01ARZ3NDEKTSV4RRFFQ69G5FAV"


def _sha256(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _payload_hash(payload: Any) -> str:
    """The form section 2.1 of ``envelope-v1.md`` gives."""
    return _sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode())


def _envelope(payload: str, payload_hash: str) -> EventEnvelope:
    wire = (
        f'{{"envelope_version":"1","schema_version":"event-envelope/1","event_id":"{_RUN}",'
        f'"global_run_id":"{_RUN}","run_id":"{_RUN}","parent_run_id":null,"event_type":"RunStarted",'
        f'"trace_id":"{"a" * 32}","span_id":"{"b" * 16}","agent_id":"agent","cluster_id":null,'
        f'"tenant_id":null,"started_at":"2026-12-24T00:00:00Z",'
        f'"payload":{payload},"payload_hash":"{payload_hash}"}}'
    )
    return EventEnvelope(**json.loads(wire))


def test_every_corpus_hash_covers_the_value_and_none_the_bytes_in_the_file() -> None:
    hashed = 0
    for path in sorted(_CORPUS.glob("[0-9]*.json")):
        text = path.read_text(encoding="utf-8")
        event = json.loads(text)
        if event["payload_hash"] is None:
            continue
        hashed += 1
        start = text.index('"payload": ') + len('"payload": ')
        _, end = json.JSONDecoder().raw_decode(text, start)
        assert _payload_hash(event["payload"]) == event["payload_hash"], path.name
        assert _sha256(text[start:end].encode()) != event["payload_hash"], path.name
    assert hashed


@pytest.mark.parametrize("case", _CASES, ids=lambda case: case["name"])
@pytest.mark.parametrize("text", ["received", "sent"])
def test_the_hash_fits_before_and_after_go_writes_the_payload(
    case: dict[str, str], text: str
) -> None:
    envelope = _envelope(case[text], case["payload_hash"])

    assert _payload_hash(envelope.payload) == envelope.payload_hash
    # And after Python writes the envelope again.
    again = json.loads(json.dumps(envelope.to_wire()))
    assert _payload_hash(again["payload"]) == again["payload_hash"]


@pytest.mark.parametrize("case", _CASES, ids=lambda case: case["name"])
def test_the_hash_fits_a_cloudevent_from_either_writer(case: dict[str, str]) -> None:
    ce = to_cloudevents(_envelope(case["received"], case["payload_hash"]))
    from_python = from_cloudevents(json.loads(json.dumps(ce)))
    del ce["data"]
    ce["data_base64"] = base64.b64encode(case["received"].encode()).decode()  # as Go writes it
    from_go = from_cloudevents(ce)

    for envelope in (from_python, from_go):
        assert _payload_hash(envelope.payload) == envelope.payload_hash == case["payload_hash"]
