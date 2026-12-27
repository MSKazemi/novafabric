"""``nova euaiact export`` says which of the runs it lists did not finish being captured."""
from __future__ import annotations

import json
from pathlib import Path

import yaml
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from novafabric._capsule_incomplete import CAPTURE_INCOMPLETE_REASON
from novafabric.cli.euaiact import euaiact_app
from novafabric.compliance.euaiact import (
    SKIPPED_NAMES_SHOWN,
    EuAiActExporter,
    skipped_summary,
)
from novafabric.serve.app import create_app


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


def _with_skipped(tmp_path: Path, extra: int = 0) -> Path:
    root = _capsules(tmp_path)
    (root / "run-no-manifest").mkdir()
    (root / "run-no-manifest" / "trace.jsonl").write_text("{}\n")
    (root / ".import-staging").mkdir()
    for index in range(extra):
        (root / f"stray-{index:02d}").mkdir()
    return root


def test_a_directory_with_no_manifest_is_reported_as_skipped(tmp_path: Path) -> None:
    skipped: list[str] = []
    records = EuAiActExporter(_with_skipped(tmp_path)).export(skipped=skipped)
    assert skipped == ["run-no-manifest"]
    assert {r["run_id"] for r in records} == {"run-whole", "run-stopped"}


def test_the_list_of_skipped_names_is_bounded_and_the_count_is_not(tmp_path: Path) -> None:
    skipped: list[str] = []
    EuAiActExporter(_with_skipped(tmp_path, extra=30)).export(skipped=skipped)
    summary = skipped_summary(skipped)
    assert summary["count"] == 31
    assert len(summary["names"]) == SKIPPED_NAMES_SHOWN


def test_only_a_skipped_directory_that_may_be_a_capsule_is_called_damaged(
    tmp_path: Path,
) -> None:
    root = _with_skipped(tmp_path)
    (root / "stray").mkdir()
    skipped: list[str] = []
    EuAiActExporter(root).export(skipped=skipped)
    summary = skipped_summary(skipped, root)
    assert summary["count"] == 2
    assert summary["damaged"] == {"count": 1, "names": ["run-no-manifest"]}
    assert "damaged" not in skipped_summary(["stray"], root)


def test_the_command_names_the_skipped_directory_beside_the_json(tmp_path: Path) -> None:
    result = CliRunner().invoke(
        euaiact_app, ["export", "--capsules-dir", str(_with_skipped(tmp_path))]
    )
    assert result.exit_code == 0, result.output
    assert "1 directory(ies): run-no-manifest" in result.stderr
    assert "no capsule.yaml" in result.stderr
    assert "run-no-manifest" not in result.stdout


def test_the_command_says_so_when_every_directory_was_skipped(tmp_path: Path) -> None:
    (tmp_path / "capsules" / "run-no-manifest").mkdir(parents=True)
    result = CliRunner().invoke(
        euaiact_app, ["export", "--capsules-dir", str(tmp_path / "capsules")]
    )
    assert result.exit_code == 0, result.output
    assert "run-no-manifest" in result.stderr


def test_the_api_reports_skipped_directories_and_keeps_the_reason(tmp_path: Path) -> None:
    app = create_app(token="t", capsule_dir=_with_skipped(tmp_path))
    client = TestClient(app, base_url="http://127.0.0.1")
    body = client.post(
        "/api/compliance/euaiact/export", json={}, headers={"Authorization": "Bearer t"}
    ).json()
    assert body["skipped_directories"] == {
        "count": 1,
        "names": ["run-no-manifest"],
        "reason": "no capsule.yaml",
        "damaged": {"count": 1, "names": ["run-no-manifest"]},
    }
    rows = {r["run_id"]: r for r in body["records"]}
    assert rows["run-stopped"]["capture_incomplete"] == CAPTURE_INCOMPLETE_REASON
    assert body["incomplete_records"] == 1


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
