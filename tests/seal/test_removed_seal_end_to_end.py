"""A real capture, sealed, whose seal is then deleted, reads as tampering, end to end.

No fake log and no hand-built manifest: the capture writes its own seal and its own log
entry (``novaseal.yaml`` names the log), the seal is deleted, and ``nova verify`` must exit
1 and say TAMPERED. Before the seal is deleted the same capsule verifies.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app

from .test_replay_capsule_verifies_when_sealed import (  # noqa: F401 -- fixtures
    _capture,
    _isolated,
    sealing,
)

runner = CliRunner()


def _verify(capsule: Path) -> tuple[int, str]:
    result = runner.invoke(app, ["verify", str(capsule)])
    return result.exit_code, " ".join(result.output.split())


@pytest.mark.usefixtures("_isolated", "sealing")
def test_a_captured_capsule_verifies_then_reads_tampered_once_its_seal_is_deleted(
    tmp_path: Path,
) -> None:
    capsule = _capture(tmp_path)

    code, output = _verify(capsule)
    assert code == 0, output

    shutil.rmtree(capsule / ".seal")

    code, output = _verify(capsule)
    assert code == 1, output
    assert "TAMPERED" in output, output
    assert "not sealed" not in output
