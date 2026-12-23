"""``nova diff`` compares the asset versions two runs recorded."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from novafabric.diff import DiffEngine
from novafabric.diff._format import format_text


def _resolved(version: str, label: str = "production") -> dict[str, Any]:
    return {
        "asset_ref": f"triage@{version}",
        "resolution": {
            "asset_type": "prompt",
            "asset_name": "triage",
            "resolved_label": label,
            "resolved_version": version,
            "resolved_content_hash": "sha256:" + version * 64,
        },
    }


def _capsule(root: Path, name: str, *records: dict[str, Any]) -> Path:
    capsule = root / name
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text(f"run_id: {name}\n")
    (capsule / "assets.jsonl").write_text("".join(json.dumps(r) + "\n" for r in records))
    return capsule


def test_another_version_is_a_change(tmp_path: Path) -> None:
    report = DiffEngine().compare(
        _capsule(tmp_path, "a", _resolved("1")), _capsule(tmp_path, "b", _resolved("2"))
    )
    assert report.has_changes and report.is_complete
    assert [c["change"] for c in report.as_dict()["sections"]["assets"]["changes"]] == ["changed"]
    assert "prompt:triage: 1 (sha256:111111111111) → 2" in format_text(report)


def test_label_drift_with_the_same_version_is_not_a_change(tmp_path: Path) -> None:
    report = DiffEngine().compare(
        _capsule(tmp_path, "a", _resolved("1", "production")),
        _capsule(tmp_path, "b", _resolved("1", "rollback")),
    )
    assert not report.has_changes and report.is_complete
    assert "assets" not in report.as_dict()["sections"]


def test_two_unresolved_versions_are_not_reported_as_equal(tmp_path: Path) -> None:
    unresolved = {"requested_ref": "prompt:triage@production", "resolved_version": "unknown"}
    report = DiffEngine().compare(
        _capsule(tmp_path, "a", unresolved), _capsule(tmp_path, "b", unresolved)
    )
    assert not report.is_complete
    assert report.as_dict()["assets_not_comparable"] == ["prompt:triage"]
    assert "No differences found." not in format_text(report).splitlines()


def test_a_record_naming_no_asset_makes_the_comparison_incomplete(tmp_path: Path) -> None:
    report = DiffEngine().compare(
        _capsule(tmp_path, "a", {"note": "x"}), _capsule(tmp_path, "b")
    )
    assert report.skipped_malformed_lines["a"]["assets"] == 1
    assert not report.is_complete
