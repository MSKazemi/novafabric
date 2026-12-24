# tests/test_lineage_capture_integration.py
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

from novafabric.capture.orchestrator import CaptureOrchestrator


def test_capture_writes_lineage_jsonl(tmp_path: Path) -> None:
    orch = CaptureOrchestrator(base_dir=tmp_path / "runs")
    result = orch.run(command=[sys.executable, "-c", "pass"])
    lineage_path = result.capsule_dir / "lineage.jsonl"
    assert lineage_path.exists()


def test_capture_lineage_is_valid_json(tmp_path: Path) -> None:
    import json
    orch = CaptureOrchestrator(base_dir=tmp_path / "runs")
    result = orch.run(command=[sys.executable, "-c", "pass"])
    lineage_path = result.capsule_dir / "lineage.jsonl"
    for line in lineage_path.read_text().splitlines():
        if line.strip():
            json.loads(line)  # raises if invalid


def test_capture_succeeds_even_if_db_path_is_unwritable(tmp_path: Path) -> None:
    import os
    # Point NOVAFABRIC_DB_PATH to an unwritable location
    os.environ["NOVAFABRIC_DB_PATH"] = "/root/no-permission.db"
    try:
        orch = CaptureOrchestrator(base_dir=tmp_path / "runs")
        result = orch.run(command=[sys.executable, "-c", "pass"])
        # Capture should succeed — DB failure is a warning, not fatal
        assert result.exit_code == 0
        assert (result.capsule_dir / "lineage.jsonl").exists()
    finally:
        del os.environ["NOVAFABRIC_DB_PATH"]


def test_capture_emits_openlineage_events_to_file_when_env_set(tmp_path: Path) -> None:
    import json
    import os
    ol_file = tmp_path / "ol.ndjson"
    os.environ["OPENLINEAGE_FILE"] = str(ol_file)
    try:
        orch = CaptureOrchestrator(base_dir=tmp_path / "runs")
        orch.run(command=[sys.executable, "-c", "pass"])
        assert ol_file.exists()
        lines = [line for line in ol_file.read_text().splitlines() if line.strip()]
        assert len(lines) >= 2
        event_types = [json.loads(line)["eventType"] for line in lines]
        assert "START" in event_types
        assert "COMPLETE" in event_types
    finally:
        del os.environ["OPENLINEAGE_FILE"]


def test_capture_succeeds_when_openlineage_url_unreachable(tmp_path: Path) -> None:
    import os
    os.environ["OPENLINEAGE_URL"] = "http://localhost:19999"
    try:
        orch = CaptureOrchestrator(base_dir=tmp_path / "runs")
        result = orch.run(command=[sys.executable, "-c", "pass"])
        assert result.exit_code == 0
    finally:
        del os.environ["OPENLINEAGE_URL"]


def test_capture_says_how_many_lineage_lines_were_not_sent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from novafabric.lineage import _openlineage

    build = _openlineage.build_complete_event

    def torn(
        run_id: str, command: list[str], capsule_dir: Path, *args: Any, **kwargs: Any
    ) -> dict[str, Any]:
        with (capsule_dir / "lineage.jsonl").open("a") as f:
            f.write("\n{torn\n")
        return build(run_id, command, capsule_dir, *args, **kwargs)

    monkeypatch.setattr(_openlineage, "build_complete_event", torn)
    monkeypatch.setenv("OPENLINEAGE_FILE", str(tmp_path / "ol.ndjson"))
    result = CaptureOrchestrator(base_dir=tmp_path / "runs").run(
        command=[sys.executable, "-c", "pass"]
    )
    assert result.exit_code == 0
    assert "1 line of lineage.jsonl could not be read" in capsys.readouterr().err
