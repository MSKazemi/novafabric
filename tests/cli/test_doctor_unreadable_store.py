"""``nova doctor`` never gives the all-clear for a store or a record it could not read."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app

runner = CliRunner()

_SECRET = "s3cret" + "-in-the-clear"


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "user"))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "nf"))
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
    (tmp_path / "nf").mkdir()


def _doctor(option: str, code: int) -> str:
    result = runner.invoke(app, ["doctor", option])
    assert result.exception is None or isinstance(result.exception, SystemExit), result.exception
    assert result.exit_code == code, result.output
    return result.output


@pytest.mark.parametrize("store", ["file", "loop", "nowhere"])
def test_recover_fails_on_a_store_it_cannot_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, store: str
) -> None:
    (tmp_path / "file").write_text("")
    (tmp_path / "loop").symlink_to("loop")
    (tmp_path / "nowhere").symlink_to("missing")
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(tmp_path / store))
    output = _doctor("--recover", 1)
    assert "cannot be read" in output
    assert "no unfinished capsule" not in output


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads every directory")
def test_recover_names_a_capsule_it_cannot_look_into(tmp_path: Path) -> None:
    capsule = tmp_path / "nf" / "capsules" / "01LOCKED"
    capsule.mkdir(parents=True)
    (capsule / "model-calls.jsonl").write_text("{}\n")
    capsule.chmod(0)
    try:
        output = _doctor("--recover", 1)
    finally:
        capsule.chmod(0o700)
    assert "01LOCKED" in output
    assert "no unfinished capsule" not in output


def test_recover_says_that_there_is_no_store_yet(tmp_path: Path) -> None:
    assert "there is no capsule store" in _doctor("--recover", 0)
    (tmp_path / "nf" / "capsules").mkdir()
    assert "no unfinished capsule" in _doctor("--recover", 0)


@pytest.mark.parametrize("line", ['{"token": "' + _SECRET, '["' + _SECRET + '"]'])
def test_check_tokens_fails_on_a_damaged_record(tmp_path: Path, line: str) -> None:
    store = tmp_path / "nf" / "tokens.jsonl"
    store.write_text('{"label": "new", "fingerprint": "bb"}\n\n' + line)
    output = _doctor("--check-tokens", 1)
    assert "first at line 3" in output
    assert "no token secret is stored in cleartext" not in output
    assert _SECRET not in output


@pytest.mark.parametrize("target", ["tokens.jsonl", "missing"])
def test_check_tokens_fails_on_a_link_it_cannot_follow(tmp_path: Path, target: str) -> None:
    (tmp_path / "nf" / "tokens.jsonl").symlink_to(target)
    assert "cannot read token store" in _doctor("--check-tokens", 1)


def test_check_tokens_passes_when_there_is_no_store() -> None:
    assert "no token secret is stored in cleartext" in _doctor("--check-tokens", 0)
