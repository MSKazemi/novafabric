"""``nova evidence completeness`` says when the capsule's seal does not verify.

The report is an account of what the capsule holds, so it is still written and the exit
code stays 0. What it must not do is read a changed capsule as if nothing had happened.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from _sealed_capsule import seal_home, sealed_capsule, unusable_seal
from assurance_challenge import corpus
from typer.testing import CliRunner, Result

from novafabric.cli.main import app
from novafabric.evidence.completeness import CompletenessAssertion, CoverageReport
from novafabric.evidence.signing import generate_keypair

MODES = pytest.mark.parametrize("mode", [[], ["--coverage"]], ids=["assertion", "coverage"])


@pytest.fixture
def capsule(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    seal_home(tmp_path / "home", monkeypatch)
    return sealed_capsule(tmp_path / "runs" / "cap")


def _completeness(capsule: Path, *args: str) -> Result:
    return CliRunner().invoke(app, ["evidence", "completeness", str(capsule), *args])


def _assert_said(result: Result) -> None:
    assert result.exit_code == 0, result.output
    body = json.loads(result.stdout)
    assert body["seal_status"] in ("invalid", "digest_mismatch")
    assert body["seal_reason"]
    assert body["run_id"]  # the account itself is still there
    said = " ".join(result.stderr.split())
    assert "does not verify" in said and body["seal_reason"] in said
    assert "nova verify" in said


@MODES
@pytest.mark.parametrize("kind", ["file", "fifo", "dangling-link", "no-access", "envelope-no-access"])
def test_a_seal_that_cannot_be_read_is_said(capsule: Path, kind: str, mode: list[str]) -> None:
    with unusable_seal(capsule, kind):
        result = _completeness(capsule, *mode)
    _assert_said(result)


@MODES
def test_a_capsule_edited_after_sealing_is_said(capsule: Path, mode: list[str]) -> None:
    (capsule / "outputs" / "stdout.txt").write_text("edited after sealing\n")
    _assert_said(_completeness(capsule, *mode))


@MODES
def test_the_written_file_says_it_too(capsule: Path, tmp_path: Path, mode: list[str]) -> None:
    out = tmp_path / "report.json"
    with unusable_seal(capsule, "file"):
        result = _completeness(capsule, *mode, "-o", str(out))
    assert result.exit_code == 0, result.output
    assert json.loads(out.read_text())["seal_status"] == "invalid"
    assert "does not verify" in result.stderr


@MODES
def test_a_seal_that_was_deleted_is_said(capsule: Path, mode: list[str]) -> None:
    shutil.rmtree(capsule / ".seal")  # this host's log still knows the capsule was sealed
    _assert_said(_completeness(capsule, *mode))


def _assert_nothing_added(result: Result, mode: list[str]) -> None:
    assert result.exit_code == 0, result.output
    model = CoverageReport if mode else CompletenessAssertion
    assert set(json.loads(result.stdout)) == set(model.model_fields)
    assert "does not verify" not in result.stderr


@MODES
def test_nothing_is_added_for_a_seal_that_verifies(capsule: Path, mode: list[str]) -> None:
    _assert_nothing_added(_completeness(capsule, *mode), mode)


@MODES
def test_nothing_is_added_for_a_capsule_never_sealed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: list[str]
) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    corpus.write(tmp_path / "plain", corpus.files(), corpus.manifest())
    _assert_nothing_added(_completeness(tmp_path / "plain", *mode), mode)


@pytest.mark.parametrize("kind", ["file", "dangling-link", "no-access"])
def test_nothing_is_signed_over_a_seal_that_cannot_be_read(
    capsule: Path, tmp_path: Path, kind: str
) -> None:
    key, _ = generate_keypair(tmp_path / "keys")
    out = tmp_path / "signed.json"
    with unusable_seal(capsule, kind):
        result = _completeness(capsule, "--key", str(key), "-o", str(out))
    assert result.exit_code == 2, result.output
    assert not out.exists()
