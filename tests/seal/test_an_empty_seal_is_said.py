"""``.seal/`` without its signed manifest: the copy is read, and that is said."""

from __future__ import annotations

import logging
import shutil
from pathlib import Path

import pytest
from _sealed_capsule import seal_home, sealed_capsule
from typer.testing import CliRunner

from novafabric._capsule_manifest import read_capsule_manifest
from novafabric.cli.main import app

SAID = "holds no signed manifest"


@pytest.fixture
def capsule(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    seal_home(tmp_path / "home", monkeypatch)
    return sealed_capsule(tmp_path / "runs" / "cap")


def _empty(capsule: Path) -> None:
    shutil.rmtree(capsule / ".seal")
    (capsule / ".seal").mkdir()


def test_a_reader_of_the_manifest_says_it_once(
    capsule: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING):
        read_capsule_manifest(capsule)
        assert SAID not in caplog.text
        _empty(capsule)
        found = read_capsule_manifest(capsule)
        read_capsule_manifest(capsule)
    assert found is not None and found.source == "capsule.yaml"
    assert caplog.text.count(SAID) == 1
    assert "cap" in caplog.text and str(capsule.parent) not in caplog.text


def test_a_reader_that_flags_it_itself_and_an_unsealed_capsule_say_nothing(
    capsule: Path, caplog: pytest.LogCaptureFixture
) -> None:
    _empty(capsule)
    with caplog.at_level(logging.WARNING):
        read_capsule_manifest(capsule, flags_unusable_seal=True)
        shutil.rmtree(capsule / ".seal")
        read_capsule_manifest(capsule)
    assert SAID not in caplog.text


def test_a_report_names_it_as_a_finding(capsule: Path) -> None:
    _empty(capsule)
    result = CliRunner().invoke(app, ["cost", "estimate", str(capsule)])
    assert result.exit_code == 0, result.output
    assert "does not verify" in " ".join(result.stderr.split())
