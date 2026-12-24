"""``nova export-evidence`` stages where the server exports do, and sweeps what they sweep."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric._staging import EXPORT_STAGING
from novafabric.capture import _run_lock
from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.cli.main import app
from novafabric.evidence.bundle import EvidenceBundleBuilder
from novafabric.evidence.signing import generate_keypair


@pytest.fixture
def evidence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("NOVAFABRIC_EVIDENCE_DIR", str(tmp_path / "evidence"))
    return tmp_path / "evidence"


@pytest.fixture
def staged_in(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """Every folder a bundle was staged in, with its export directory still there."""
    seen: list[Path] = []
    real = EvidenceBundleBuilder._zip_staging

    def watched(self: EvidenceBundleBuilder, staging: Path) -> None:
        seen.append(staging)
        real(self, staging)

    monkeypatch.setattr(EvidenceBundleBuilder, "_zip_staging", watched)
    return seen


def _export(tmp_path: Path, output: Path) -> object:
    run = CaptureOrchestrator(base_dir=tmp_path / "runs").run(command=[sys.executable, "-c", "pass"])
    keys = tmp_path / "keys"
    keys.mkdir()
    key, _pub = generate_keypair(keys)
    args = ["export-evidence", str(run.capsule_dir), "--key", str(key), "--output", str(output)]
    return CliRunner().invoke(app, args)


@pytest.mark.parametrize("inside", [True, False])
def test_the_command_stages_in_the_evidence_folder_and_removes_a_killed_ones_copy(
    tmp_path: Path, evidence: Path, staged_in: list[Path], inside: bool
) -> None:
    area = evidence / EXPORT_STAGING
    killed = area / "KILLED"
    killed.mkdir(parents=True)
    (killed / "trace.jsonl").write_text("content")
    lock = _run_lock.take(area, "KILLED")
    assert lock is not None
    os.close(lock)  # as the kernel does for a killed process

    output = (evidence if inside else tmp_path) / "mine.zip"
    result = _export(tmp_path, output)
    assert result.exit_code == 0, result.output
    (staging,) = staged_in
    assert staging.is_relative_to(area)
    assert output.is_file()
    assert [p.name for p in evidence.iterdir()] == (["mine.zip"] if inside else [])


def test_an_evidence_folder_that_cannot_be_used_does_not_stop_the_export(
    tmp_path: Path, evidence: Path, staged_in: list[Path]
) -> None:
    evidence.write_text("a file, not a folder")
    result = _export(tmp_path, tmp_path / "mine.zip")
    assert result.exit_code == 0, result.output
    assert "cannot be used for staging" in result.stderr
    assert (tmp_path / "mine.zip").is_file()
    (staging,) = staged_in
    assert not staging.exists()
