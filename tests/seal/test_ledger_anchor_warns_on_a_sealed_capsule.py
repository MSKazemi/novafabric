"""``nova ledger anchor`` on a sealed capsule says what the seal does not cover.

The chains and the checkpoint are added after the seal, which strict
verification reports. The command still anchors.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from typer.testing import CliRunner

from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.cli.main import app

from .test_replay_capsule_verifies_when_sealed import (  # noqa: F401 -- fixtures
    _isolated,
    sealing,
)

runner = CliRunner()

WARNING = ".ledger/ is not covered by the seal; nova verify --strict will report it"


def _capture(tmp_path: Path) -> Path:
    orch = CaptureOrchestrator(base_dir=tmp_path / "runs")
    return orch.run(command=[sys.executable, "-c", "print('hi')"]).capsule_dir


def _key(tmp_path: Path) -> Path:
    path = tmp_path / "ledger.pem"
    path.write_bytes(
        Ed25519PrivateKey.generate().private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return path


@pytest.mark.usefixtures("sealing")
def test_anchoring_a_sealed_capsule_warns_once(tmp_path: Path) -> None:
    capsule = _capture(tmp_path)

    result = runner.invoke(
        app, ["ledger", "anchor", str(capsule), "--key", str(_key(tmp_path))]
    )

    assert result.exit_code == 0, result.output
    assert (capsule / ".ledger" / "checkpoint.json").is_file()
    assert result.stderr.count(WARNING) == 1, result.stderr
    assert WARNING not in result.stdout
    assert runner.invoke(app, ["verify", str(capsule)]).exit_code == 0
    assert runner.invoke(app, ["verify", "--strict", str(capsule)]).exit_code == 1


def test_anchoring_an_unsealed_capsule_does_not_warn(tmp_path: Path) -> None:
    capsule = _capture(tmp_path)

    result = runner.invoke(
        app, ["ledger", "anchor", str(capsule), "--key", str(_key(tmp_path))]
    )

    assert result.exit_code == 0, result.output
    assert result.stderr == ""
