"""``energy attest`` and ``export-c2pa`` never overwrite a file a seal covers.

A capture can seal the very files these two commands write: the provenance marker
of ``--mark-provenance`` and job-level energy receipts. Writing them again changed
sealed bytes, so the capsule stopped verifying.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.cli.main import app

from .test_replay_capsule_verifies_when_sealed import (  # noqa: F401 -- fixtures
    _isolated,
    sealing,
)

runner = CliRunner()
MARKER = "c2pa-manifest.json"
RECEIPTS = "energy-receipts.jsonl"

#: A workload that records one model call, as a hook would.
_MODEL_CALL = """
import os, pathlib
capsule = pathlib.Path(os.environ["NOVAFABRIC_CAPSULE_DIR"])
with (capsule / "model-calls.jsonl").open("a") as calls:
    calls.write('{"model_call_id": "m1", "started_at": "2026-01-01T00:00:00Z", '
                '"finished_at": "2026-01-01T00:00:01Z"}\\n')
"""

#: ... and the job-level energy receipt the SLURM runner adds before the seal.
_JOB_RECEIPT = """
from novafabric.runners._slurm_energy import capture_slurm_energy
capture_slurm_energy(capsule_dir=capsule, job_id="1", run_id="r", node_id="n",
                     sacct_output="ConsumedEnergyRaw|Elapsed\\n500|00:00:02\\n")
"""


def _capture(tmp_path: Path, code: str, *, mark_provenance: bool = False) -> Path:
    orch = CaptureOrchestrator(base_dir=tmp_path / "runs", mark_provenance=mark_provenance)
    return orch.run(command=[sys.executable, "-c", code]).capsule_dir


def _verify(capsule: Path) -> int:
    return runner.invoke(app, ["verify", str(capsule)]).exit_code


def _assert_refused(capsule: Path, name: str, args: list[str]) -> None:
    """*args* exits non-zero, says why, and leaves *name* and the seal as they were."""
    before = (capsule / name).read_bytes()

    result = runner.invoke(app, args, terminal_width=400)

    said = " ".join(result.output.replace("│", " ").split())
    assert result.exit_code == 2, result.output
    assert "Nothing was written" in said, result.output
    assert (capsule / name).read_bytes() == before
    assert _verify(capsule) == 0


@pytest.mark.usefixtures("sealing")
def test_energy_attest_keeps_sealed_receipts(tmp_path: Path) -> None:
    capsule = _capture(tmp_path, _MODEL_CALL + _JOB_RECEIPT)
    assert (capsule / ".seal").is_dir() and _verify(capsule) == 0

    _assert_refused(capsule, RECEIPTS, ["energy", "attest", str(capsule)])


@pytest.mark.usefixtures("sealing")
def test_export_c2pa_keeps_the_sealed_provenance_marker(tmp_path: Path) -> None:
    capsule = _capture(tmp_path, _MODEL_CALL, mark_provenance=True)
    assert (capsule / ".seal").is_dir() and _verify(capsule) == 0

    _assert_refused(capsule, MARKER, ["export-c2pa", str(capsule)])

    outside = tmp_path / "manifest.json"
    result = runner.invoke(app, ["export-c2pa", str(capsule), "--output", str(outside)])
    assert result.exit_code == 0, result.output
    assert outside.is_file() and _verify(capsule) == 0


@pytest.mark.usefixtures("sealing")
def test_export_c2pa_never_writes_over_the_manifest_or_the_seal(tmp_path: Path) -> None:
    capsule = _capture(tmp_path, _MODEL_CALL)
    link = tmp_path / "latest"
    link.symlink_to(capsule)

    for target in (capsule / "capsule.yaml", link / "model-calls.jsonl"):
        args = ["export-c2pa", str(capsule), "--output", str(target)]
        _assert_refused(capsule, target.name, args)
    args = ["export-c2pa", str(capsule), "--output", str(capsule / ".seal" / "manifest.dsse")]
    _assert_refused(capsule, ".seal/manifest.dsse", args)


@pytest.mark.usefixtures("sealing")
def test_a_named_output_may_still_add_a_file_the_seal_does_not_cover(tmp_path: Path) -> None:
    capsule = _capture(tmp_path, _MODEL_CALL)
    assert not (capsule / RECEIPTS).exists() and not (capsule / MARKER).exists()

    for args, name in (
        (["energy", "attest", str(capsule)], RECEIPTS),
        (["export-c2pa", str(capsule)], MARKER),
    ):
        for _ in range(2):  # an added file may be written again
            result = runner.invoke(app, [*args, "--output", str(capsule / name)])
            assert result.exit_code == 0, result.output
        assert (capsule / name).is_file()
    assert _verify(capsule) == 0


def test_an_unsealed_capsule_is_written_as_before(tmp_path: Path) -> None:
    capsule = _capture(tmp_path, _MODEL_CALL + _JOB_RECEIPT)

    for args in (["energy", "attest", str(capsule)], ["export-c2pa", str(capsule)]):
        result = runner.invoke(app, args)
        assert result.exit_code == 0, result.output


def test_an_unsealed_capsule_keeps_a_marker_its_manifest_lists(tmp_path: Path) -> None:
    capsule = _capture(tmp_path, _MODEL_CALL, mark_provenance=True)
    before = (capsule / MARKER).read_bytes()

    result = runner.invoke(app, ["export-c2pa", str(capsule)])

    assert result.exit_code == 1, result.output
    assert (capsule / MARKER).read_bytes() == before
    outside = tmp_path / "manifest.json"
    result = runner.invoke(app, ["export-c2pa", str(capsule), "--output", str(outside)])
    assert result.exit_code == 0 and outside.is_file(), result.output
