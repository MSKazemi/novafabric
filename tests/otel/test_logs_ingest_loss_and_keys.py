"""OTLP logs ingest: nothing is dropped silently, and keys are masked like values."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from novafabric.otel.logs_ingest import OTLPLogsIngestError, ingest_otlp_logs_body

_KEY = "AKIA" + "IOSFODNN7EXAMPLQ"
_TRACE = "1" * 32


def _ingest(payload: Any, store: Path) -> dict[str, Any]:
    return ingest_otlp_logs_body(
        json.dumps(payload).encode(), "application/json", store_dir=store, store_body=True
    )


@pytest.mark.parametrize(
    "resource_logs",
    [["x"], [{"scopeLogs": ["x"]}], [{"scopeLogs": [{"logRecords": [{}, "x"]}]}]],
)
def test_a_non_object_entry_is_refused(tmp_path: Path, resource_logs: list[Any]) -> None:
    with pytest.raises(OTLPLogsIngestError, match="must be an object"):
        _ingest({"resourceLogs": resource_logs}, tmp_path)
    assert not list(tmp_path.rglob("*.jsonl"))


def test_keys_and_severity_number_text_are_not_stored_raw(tmp_path: Path) -> None:
    record = {
        "traceId": _TRACE,
        "severityNumber": f"see {_KEY}",
        "attributes": [
            {"key": f"hdr.{_KEY}", "value": {"stringValue": "a"}},
            {"key": "hdr.AKIA" + "IOSFODNN7EXAMPLZ", "value": {"stringValue": "b"}},
        ],
    }
    response = _ingest({"resourceLogs": [{"scopeLogs": [{"logRecords": [record]}]}]}, tmp_path)
    text = (tmp_path / "traces" / f"{_TRACE}.jsonl").read_text()
    stored = json.loads(text)
    assert _KEY not in text
    assert "severity_number" not in stored
    # two keys that mask alike keep both values
    assert sorted(stored["attributes"].values()) == ["a", "b"]
    assert stored["attribute_keys"] == list(stored["attributes"])
    assert response["redacted_fields"] == 2


def test_severity_number_enum_name_is_kept(tmp_path: Path) -> None:
    record = {"traceId": _TRACE, "severityNumber": "SEVERITY_NUMBER_WARN2"}
    _ingest({"resourceLogs": [{"scopeLogs": [{"logRecords": [record]}]}]}, tmp_path)
    stored = json.loads((tmp_path / "traces" / f"{_TRACE}.jsonl").read_text())
    assert stored["severity_number"] == "SEVERITY_NUMBER_WARN2"
