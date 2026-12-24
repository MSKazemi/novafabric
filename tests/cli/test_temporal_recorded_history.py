"""``nova capsule import-temporal`` on a history from a real Temporal dev server.

``integrations/temporal/live/record.py`` makes the two files; they are the server's
export as it is, so nothing here may be edited by hand. The other fixture in this
folder is written by hand and covers what the sample does not do.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.cli.main import app

RECORDED = Path(__file__).parents[1] / "fixtures" / "temporal" / "recorded"


@pytest.fixture
def history() -> Path:
    return recorded_history()


def recorded_history() -> Path:
    path = RECORDED / "history.json"
    if not path.is_file():
        pytest.skip(
            "the recorded Temporal history is missing: run integrations/temporal/live/record.py on a "
            "Linux machine and copy its two files to tests/fixtures/temporal/recorded/"
        )
    return path


def _import(source: Path, store: Path) -> tuple[Path, dict[str, Any], list[dict[str, Any]]]:
    result = CliRunner().invoke(
        app, ["capsule", "import-temporal", str(source), "--capsule-dir", str(store)]
    )
    assert result.exit_code == 0, result.output
    (capsule,) = store.iterdir()
    manifest = yaml.safe_load((capsule / "capsule.yaml").read_text(encoding="utf-8"))
    lines = (capsule / "tool-calls.jsonl").read_text(encoding="utf-8").splitlines()
    return capsule, manifest, [json.loads(line) for line in lines]


def test_the_recorded_file_is_the_export_the_manifest_names(history: Path) -> None:
    manifest = json.loads((RECORDED / "MANIFEST.json").read_text(encoding="utf-8"))

    digest = hashlib.sha256(history.read_bytes()).hexdigest()
    assert manifest["sha256"]["history.json"] == f"sha256:{digest}"


def test_a_real_history_keeps_the_retry_and_the_failed_activity(
    history: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("NOVA_CAPTURE_LEVEL", raising=False)
    capsule, manifest, calls = _import(history, tmp_path / "capsules")

    metadata = manifest["metadata"]
    # The workflow completed, but one of its activities did not. Any other reason
    # would mean that this import does not know an event the server wrote.
    assert manifest["status"] == "partial"
    assert metadata["temporal.status_reasons"] == "activity_not_successful"
    assert metadata["temporal.workflow_type"] == "OrderWorkflow"
    assert metadata["temporal.input_file_digest"]
    events = json.loads(history.read_text(encoding="utf-8"))["events"]
    run_id = events[0]["workflowExecutionStartedEventAttributes"]["originalExecutionRunId"]
    assert metadata["temporal.run_id"] == run_id

    assert [(c["tool_name"], c["status"], c["retries"]) for c in calls] == [
        ("reserve_stock", "success", 1),
        ("send_receipt", "error", 0),
    ]
    assert calls[1]["error"]["type"] == "ActivityTaskFailed"

    valid = CliRunner().invoke(app, ["validate", str(capsule)])
    assert valid.exit_code == 0, valid.output


def test_a_real_history_leaves_its_content_out_by_default(
    history: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("NOVA_CAPTURE_LEVEL", raising=False)
    capsule, _, _ = _import(history, tmp_path / "capsules")
    text = history.read_text(encoding="utf-8")
    payloads = [
        payload["data"]
        for event in json.loads(text)["events"]
        for attributes in event.values() if isinstance(attributes, dict)
        for field in ("input", "result")
        for payload in (attributes.get(field) or {}).get("payloads", [])
    ]
    assert payloads and "CANARY-FAILURE" in text  # or the check below shows nothing

    stored = b"".join(p.read_bytes() for p in capsule.rglob("*") if p.is_file())
    for secret in ("CANARY", "nova-live-worker", *payloads):
        assert secret.encode() not in stored


def test_the_forensic_level_reads_a_real_servers_payloads(
    history: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "forensic")
    _, _, calls = _import(history, tmp_path / "capsules")

    assert calls[0]["arguments"] == {"payloads": ["CANARY-INPUT order 1"]}
    assert calls[0]["result"] == {"payloads": ["CANARY-RESULT reserved"]}
    assert calls[1]["error"]["message"].startswith("CANARY-FAILURE no address")
