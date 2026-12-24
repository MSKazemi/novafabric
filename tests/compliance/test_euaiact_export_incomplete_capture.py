"""``nova euaiact export`` says which of the runs it lists did not finish being captured."""
from __future__ import annotations

import json
from pathlib import Path

import yaml
from typer.testing import CliRunner

from novafabric._capsule_incomplete import CAPTURE_INCOMPLETE_REASON
from novafabric.cli.euaiact import euaiact_app
from novafabric.compliance.euaiact import EuAiActExporter


def _capsule(root: Path, run_id: str, **manifest: object) -> None:
    capsule = root / run_id
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text(
        yaml.safe_dump({"run_id": run_id, "status": "success", **manifest})
    )


def _capsules(tmp_path: Path) -> Path:
    root = tmp_path / "capsules"
    _capsule(root, "run-whole")
    _capsule(root, "run-stopped", metadata={"capture_incomplete": "stopped before finalize"})
    return root


def test_an_incomplete_capture_is_said_to_be_incomplete(tmp_path: Path) -> None:
    records = {r["run_id"]: r for r in EuAiActExporter(_capsules(tmp_path)).export()}
    assert records["run-stopped"]["capture_incomplete"] == CAPTURE_INCOMPLETE_REASON
    assert records["run-stopped"]["status"] == "success"
    assert "capture_incomplete" not in records["run-whole"]


def test_the_command_prints_a_notice_beside_the_written_file(tmp_path: Path) -> None:
    output = tmp_path / "export.json"
    result = CliRunner().invoke(
        euaiact_app,
        ["export", "--capsules-dir", str(_capsules(tmp_path)), "--output", str(output)],
        env={"COLUMNS": "200"},
    )
    assert result.exit_code == 0, result.output
    assert CAPTURE_INCOMPLETE_REASON in " ".join(result.output.split())
    assert "run-stopped" in result.output
    marked = [r["run_id"] for r in json.loads(output.read_text()) if "capture_incomplete" in r]
    assert marked == ["run-stopped"]
