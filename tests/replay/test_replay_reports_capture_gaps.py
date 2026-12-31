"""Forensic and mocked replay say when the capsule recorded that calls may be missing.

Neither refuses: what was recorded can still be inspected and served.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from novafabric.replay import ReplayEngine, ReplayFlags
from novafabric.replay._engine import _call_gap_warnings


def _capsule(tmp_path: Path, metadata: dict[str, str]) -> Path:
    capsule = tmp_path / "cap"
    capsule.mkdir()
    manifest = {
        "run_id": "r",
        "capture_mode": "cli-wrapper",
        "command": ["true"],
        "metadata": metadata,
    }
    (capsule / "capsule.yaml").write_text(yaml.dump(manifest))
    (capsule / "env.lock").write_text(yaml.dump({"mode": "deterministic"}))
    return capsule


def _gap_warnings(warnings: list[dict[str, str]]) -> list[dict[str, str]]:
    return [w for w in warnings if w["field"] == "capture_gaps"]


@pytest.mark.parametrize("dry_run", [False, True], ids=["run", "dry-run"])
def test_forensic_reports_the_gap_and_still_succeeds(tmp_path: Path, dry_run: bool) -> None:
    result = ReplayEngine(
        capsule_dir=_capsule(tmp_path, {"wire_capture": "not-reported"}),
        flags=ReplayFlags(mode="forensic", dry_run=dry_run),
        base_dir=tmp_path / "replays",
    ).run()

    (warning,) = _gap_warnings(result.env_warnings)
    assert warning["severity"] == "major"
    assert warning["recorded"] == "wire_capture: not-reported"
    if not dry_run:
        assert result.status == "success"


def test_mocked_dry_run_reports_the_gap(tmp_path: Path) -> None:
    result = ReplayEngine(
        capsule_dir=_capsule(tmp_path, {"in_pod_capsule_sync": "failed"}),
        flags=ReplayFlags(mode="mocked", dry_run=True),
        base_dir=tmp_path / "replays",
    ).run()

    (warning,) = _gap_warnings(result.env_warnings)
    assert "no recorded response" in warning["message"]


def test_the_recorded_word_is_never_repeated_when_unknown() -> None:
    (warning,) = _call_gap_warnings("forensic", {"metadata": {"wire_capture": "SENTINEL"}})
    assert "SENTINEL" not in warning.message
    assert warning.recorded == "wire_capture: unrecognised"


@pytest.mark.parametrize(
    ("mode", "metadata"),
    [
        ("forensic", {}),
        ("mocked", {"wire_capture": "installed"}),
        ("forensic", {"workload_output": "incomplete"}),
        ("semantic", {"wire_capture": "not-reported"}),
    ],
    ids=["no-field", "installed", "output-only", "other-mode"],
)
def test_no_warning(mode: str, metadata: dict[str, str]) -> None:
    assert _call_gap_warnings(mode, {"metadata": metadata}) == []
