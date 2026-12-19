"""The configured ``merkle_db`` is never written inside a capsule.

A log inside a sealed capsule adds files to it, or writes into a file the seal
covers. A log inside the capsule being sealed changes while it is sealed.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.capture.finalize import seal_capsule
from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.cli.main import app
from novafabric.trust.novaseal import KeyConfig, NovaSeal

from .test_replay_capsule_verifies_when_sealed import (  # noqa: F401 -- fixtures
    _isolated,
    sealing,
)

runner = CliRunner()
#: Empty in a capture that calls no model, and so a valid empty database.
COVERED = "model-calls.jsonl"


def _capture(tmp_path: Path) -> Path:
    orch = CaptureOrchestrator(base_dir=tmp_path / "runs")
    return orch.run(command=[sys.executable, "-c", "print('hi')"]).capsule_dir


def _log_at(tmp_path: Path, location: Path) -> None:
    config = tmp_path / "novaseal.yaml"
    kept = [
        line for line in config.read_text().splitlines() if not line.startswith("merkle_db:")
    ]
    config.write_text("\n".join([*kept, f"merkle_db: {location}"]) + "\n")


def _state(capsule: Path) -> dict[str, bytes | None]:
    return {
        p.relative_to(capsule).as_posix(): p.read_bytes() if p.is_file() else None
        for p in sorted(capsule.rglob("*"))
    }


def _verify(capsule: Path) -> int:
    return runner.invoke(app, ["verify", str(capsule)]).exit_code


@pytest.mark.usefixtures("sealing")
@pytest.mark.parametrize("name", [COVERED, "log.db", "outputs/below/log.db"])
def test_a_capture_never_writes_the_log_into_a_sealed_capsule(
    name: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sealed = _capture(tmp_path)
    assert (sealed / COVERED).stat().st_size == 0 and _verify(sealed) == 0
    before = _state(sealed)
    _log_at(tmp_path, sealed / name)
    capsys.readouterr()

    later = _capture(tmp_path)

    assert not (later / ".seal").exists()
    assert "merkle_db" in capsys.readouterr().err
    assert _state(sealed) == before
    _log_at(tmp_path, tmp_path / "merkle.db")
    assert _verify(sealed) == 0 and _state(sealed) == before


@pytest.mark.usefixtures("sealing")
def test_the_log_is_never_inside_the_capsule_being_sealed(tmp_path: Path) -> None:
    capsule = tmp_path / "capsule"
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text("run_id: x\n")
    _log_at(tmp_path, capsule / "log.db")

    reason = seal_capsule(capsule, {"run_id": "x"})

    assert reason is not None and "merkle_db" in reason and "Nothing was written" in reason
    assert sorted(p.name for p in capsule.iterdir()) == ["capsule.yaml"]


@pytest.mark.usefixtures("sealing")
def test_the_library_refuses_a_log_inside_a_sealed_capsule(tmp_path: Path) -> None:
    sealed = _capture(tmp_path)
    before = _state(sealed)
    key = KeyConfig(
        profile="local", key_path=str(tmp_path / "seal.key"), cert_path=str(tmp_path / "seal.crt")
    )

    with pytest.raises(ValueError, match="Nothing was written"):
        NovaSeal(config=key, tsa_url="", db_path=str(sealed / "log.db"))

    assert _state(sealed) == before
