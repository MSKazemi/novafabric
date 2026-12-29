"""``record.gateway_receipt`` stores a route receipt in the capsule of the current run."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from novafabric.capture import record
from novafabric.capture._content_policy import resolve_run_content_policy
from novafabric.capture.content_digest import load_or_create_digest_key
from novafabric.capture.event_recorder import EventRecorder, set_current_recorder
from novafabric.capture.secrets import SCAN_TARGETS
from novafabric.capture.streams import CAPSULE_STREAMS
from novafabric.evidence.merkle import capsule_root
from novafabric.provenance.gateway_receipt import compare_route, parse_gateway_receipt
from novafabric.trust.novaseal._quoted import own_file

RUN_ID = "01HXGATEWAY000000000000000"
STREAM = "gateway_receipts.jsonl"
CONFIGURED = {"route": "chat-default", "provider": "openai", "model": "gpt-4o-mini"}


@pytest.fixture()
def recorder(tmp_path: Path) -> Iterator[EventRecorder]:
    live = EventRecorder(capsule_dir=tmp_path, run_id=RUN_ID, capsule_id=RUN_ID)
    set_current_recorder(live)
    yield live
    set_current_recorder(None)


def _lines(capsule_dir: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in (capsule_dir / STREAM).read_text().splitlines()]


def test_receipt_is_stored_bound_to_the_run(recorder: EventRecorder, tmp_path: Path) -> None:
    record.gateway_receipt(
        CONFIGURED, observations=[{"source": "gateway_response", "model": "gpt-4o"}]
    )
    (stored,) = _lines(tmp_path)
    receipt = parse_gateway_receipt(stored)
    assert receipt.run_id == RUN_ID
    assert compare_route(receipt).model.status == "mismatch"


def test_what_was_not_reported_is_not_stored(recorder: EventRecorder, tmp_path: Path) -> None:
    record.gateway_receipt({"route": "chat-default"})
    assert _lines(tmp_path) == [
        {"schema_version": "0.1.0", "run_id": RUN_ID, "configured": {"route": "chat-default"}}
    ]


def test_the_capsule_root_covers_the_receipt(recorder: EventRecorder, tmp_path: Path) -> None:
    record.gateway_receipt(CONFIGURED)
    sealed = capsule_root(tmp_path)
    path = tmp_path / STREAM
    path.write_text(path.read_text().replace("gpt-4o-mini", "gpt-4o"))
    assert capsule_root(tmp_path) != sealed


@pytest.mark.parametrize(
    "configured",
    [
        {"route": "sk-" + "A1b2C3d4" * 6},
        {"route": "chat-default", "prompt": "private words"},
    ],
    ids=["secret-shaped", "unknown-field"],
)
def test_a_refused_receipt_is_counted_and_its_value_is_not_kept(
    recorder: EventRecorder,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    configured: dict[str, str],
) -> None:
    assert record.gateway_receipt(configured) is None
    assert not (tmp_path / STREAM).exists()
    assert recorder.drop_counts == {STREAM: 1}
    for value in configured.values():
        if value != "chat-default":
            assert value not in caplog.text


def test_without_a_run_it_does_nothing(tmp_path: Path) -> None:
    assert record.gateway_receipt(CONFIGURED) is None
    assert not (tmp_path / STREAM).exists()


def test_drops_of_the_stream_can_be_reported_by_a_workload() -> None:
    assert STREAM in CAPSULE_STREAMS


@pytest.mark.parametrize("level", ["standard", "air_gapped", "forensic"])
def test_a_content_policy_stores_the_receipt_as_recorded(tmp_path: Path, level: str) -> None:
    """A receipt has no content field, so a run that withholds content keeps all of it."""
    load_or_create_digest_key(tmp_path / "keys")
    policy = resolve_run_content_policy(preview=True, level=level, key_dir=tmp_path / "keys")
    capsule = tmp_path / "capsule"
    capsule.mkdir()
    live = EventRecorder(
        capsule_dir=capsule, run_id=RUN_ID, capsule_id=RUN_ID, content_policy=policy
    )
    set_current_recorder(live)
    try:
        record.gateway_receipt(
            CONFIGURED,
            observations=[{"source": "gateway_response", "model": "gpt-4o"}],
            usage=[{"source": "gateway_response", "unit": "tokens", "input_tokens": 3}],
        )
    finally:
        set_current_recorder(None)
    (stored,) = _lines(capsule)
    receipt = parse_gateway_receipt(stored)
    assert receipt.configured.route == "chat-default"
    assert compare_route(receipt).model.status == "mismatch"
    assert receipt.usage[0].input_tokens == 3


def test_the_stream_is_covered_by_the_scanner_and_named_in_reports() -> None:
    assert (STREAM, "capsule-file") in SCAN_TARGETS
    assert own_file(STREAM) == STREAM
