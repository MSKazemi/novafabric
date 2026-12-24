"""``nova capsule import-temporal`` — an exported Temporal event history as a capsule."""

from __future__ import annotations

import base64
import copy
import hashlib
import json
import re
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.journal_import import temporal
from novafabric.otel.content_gate import ContentDigester

FIXTURE = (
    Path(__file__).parents[1] / "fixtures" / "temporal" / "history-retry-continue-as-new.json"
)
runner = CliRunner()


def _history() -> dict[str, Any]:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def _import(tmp_path: Path, source: Path = FIXTURE) -> Path:
    result = runner.invoke(
        app,
        ["capsule", "import-temporal", str(source), "--capsule-dir", str(tmp_path / "capsules")],
    )
    assert result.exit_code == 0, result.output
    (capsule,) = (tmp_path / "capsules").iterdir()
    return capsule


def _calls(capsule: Path) -> list[dict[str, Any]]:
    lines = (capsule / "tool-calls.jsonl").read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines]


def _all_bytes(capsule: Path) -> bytes:
    return b"".join(p.read_bytes() for p in capsule.rglob("*") if p.is_file())


def test_history_becomes_a_valid_capsule_with_outcomes_and_retries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("NOVA_CAPTURE_LEVEL", raising=False)
    capsule = _import(tmp_path)

    manifest = yaml.safe_load((capsule / "capsule.yaml").read_text(encoding="utf-8"))
    assert manifest["capture_mode"] == "manual"
    assert manifest["command"] == []
    assert manifest["status"] == "partial"
    assert manifest["tool_call_count"] == 3
    assert manifest["metadata"]["temporal.status_reasons"].split(",") == [
        "activity_not_successful",
        "continued_as_new",
        "activity_outcome_unknown",
    ]
    assert manifest["metadata"]["temporal.new_execution_run_id"].startswith("22222222")

    charge, email, ledger = _calls(capsule)
    assert (charge["tool_name"], charge["status"], charge["retries"]) == (
        "charge_card",
        "success",
        2,
    )
    assert (email["tool_name"], email["status"]) == ("send_email", "error")
    assert ledger["status"] == "error"
    assert ledger["error"]["type"] == "TemporalOutcomeUnknown"
    facts = charge["extensions"]["io.novafabric.temporal"]
    assert facts["scheduled_event_id"] == 2
    assert facts["content_withheld"]["result"]["digest"]["digest"]

    valid = runner.invoke(app, ["validate", str(capsule)])
    assert valid.exit_code == 0, valid.output


def test_payloads_and_failure_text_are_not_stored_by_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("NOVA_CAPTURE_LEVEL", raising=False)
    stored = _all_bytes(_import(tmp_path))

    for payload in _history()["events"]:
        for attrs in (v for v in payload.values() if isinstance(v, dict)):
            for field in ("input", "result"):
                for item in attrs.get(field, {}).get("payloads", []):
                    assert item["data"].encode() not in stored
    assert b"CANARY" not in stored


def test_forensic_level_stores_decoded_json_payloads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "forensic")
    charge = _calls(_import(tmp_path))[0]

    assert charge["arguments"] == {"payloads": [{"card": "CANARY-ARGS"}]}
    assert charge["result"] == {"payloads": [{"receipt": "CANARY-RESULT"}]}


def test_forensic_level_never_stores_a_payload_it_cannot_decode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An opaque blob would pass the secret scan unread, so it stays withheld."""
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "forensic")
    history = _history()
    blob = base64.b64encode(b"opaque-bytes").decode()
    encoding = base64.b64encode(b"binary/encrypted").decode()
    history["events"][1]["activityTaskScheduledEventAttributes"]["input"] = {
        "payloads": [{"metadata": {"encoding": encoding}, "data": blob}]
    }
    source = tmp_path / "history.json"
    source.write_text(json.dumps(history))
    capsule = _import(tmp_path, source)

    assert "arguments" not in _calls(capsule)[0]
    assert blob.encode() not in _all_bytes(capsule)


def test_the_web_ui_event_type_spelling_is_read(tmp_path: Path) -> None:
    history = _history()
    for event in history["events"]:
        words = event["eventType"].removeprefix("EVENT_TYPE_").split("_")
        event["eventType"] = "".join(w.capitalize() for w in words)

    assert temporal.parse_history(history).activities == temporal.parse_history(
        _history()
    ).activities


def _metadata(capsule: Path) -> dict[str, str]:
    metadata = yaml.safe_load((capsule / "capsule.yaml").read_text(encoding="utf-8"))["metadata"]
    assert isinstance(metadata, dict)
    return metadata


def test_the_input_file_is_named_by_a_keyed_digest_of_its_bytes(tmp_path: Path) -> None:
    same = tmp_path / "copy.json"
    same.write_bytes(FIXTURE.read_bytes())
    # The same history, one byte longer: another file.
    other = tmp_path / "other.json"
    other.write_bytes(FIXTURE.read_bytes() + b"\n")

    first, again, changed = (
        _import(tmp_path / name, source)
        for name, source in (("a", FIXTURE), ("b", same), ("c", other))
    )

    digest = _metadata(first)["temporal.input_file_digest"]
    assert re.fullmatch("[0-9A-F]{64}", digest)
    assert _metadata(first)["temporal.content_key_id"]
    assert _metadata(again)["temporal.input_file_digest"] == digest
    assert _metadata(changed)["temporal.input_file_digest"] != digest
    # A plain hash would let a holder of the capsule test guesses of the withheld content.
    plain = hashlib.sha256(FIXTURE.read_bytes()).hexdigest().encode()
    assert plain not in _all_bytes(first).lower()


def test_without_a_digest_key_the_file_digest_is_left_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        temporal, "resolve_digester", lambda: ContentDigester(unavailable="key_unavailable")
    )

    assert "temporal.input_file_digest" not in _metadata(_import(tmp_path))


def _duplicate_id(history: dict[str, Any]) -> None:
    history["events"][2]["eventId"] = history["events"][1]["eventId"]


def _second_outcome(history: dict[str, Any]) -> None:
    extra = copy.deepcopy(history["events"][3])
    extra["eventId"] = "99"
    history["events"].append(extra)


def _no_events(history: dict[str, Any]) -> None:
    history["events"] = []


@pytest.mark.parametrize("damage", [_duplicate_id, _second_outcome, _no_events])
def test_conflicting_or_empty_histories_are_refused_and_nothing_is_written(
    tmp_path: Path, damage: Any
) -> None:
    history = _history()
    damage(history)
    source = tmp_path / "history.json"
    source.write_text(json.dumps(history))

    result = runner.invoke(
        app,
        ["capsule", "import-temporal", str(source), "--capsule-dir", str(tmp_path / "capsules")],
    )

    assert result.exit_code == 2, result.output
    assert not (tmp_path / "capsules").exists()


@pytest.mark.parametrize(
    "text",
    [
        "not json",
        "[]",
        '{"events": [], "events": []}',
        '{"events": NaN}',
        '{"events":' + "[" * 100_000 + "]" * 100_000 + "}",
    ],
    ids=["text", "array", "duplicate-key", "nan", "deep"],
)
def test_malformed_input_is_refused(tmp_path: Path, text: str) -> None:
    source = tmp_path / "history.json"
    source.write_text(text)

    with pytest.raises(temporal.JournalImportError):
        temporal.read_history(source)


def test_size_and_event_limits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(temporal, "MAX_EVENTS", 3)
    with pytest.raises(temporal.JournalImportError, match="events"):
        temporal.parse_history(_history())
    monkeypatch.setattr(temporal, "MAX_HISTORY_BYTES", 10)
    with pytest.raises(temporal.JournalImportError, match="larger"):
        temporal.read_history(FIXTURE)


def test_a_gap_in_event_ids_is_recorded(tmp_path: Path) -> None:
    history = _history()
    del history["events"][4]

    assert "event_id_gap" in temporal.parse_history(history).status_reasons
