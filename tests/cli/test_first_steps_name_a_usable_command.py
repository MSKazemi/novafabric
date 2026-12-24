"""The first commands name a next step that works: read-only home, spaces, `nova serve`."""

from __future__ import annotations

import errno
import os
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric._paths import unwritable_home_hint
from novafabric.capture import finalize
from novafabric.cli.main import app

WAY_OUT = "Set NOVAFABRIC_HOME to a directory you can write to."


@pytest.fixture()
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """``nova_home()`` under a parent where nothing can be created, for root too."""
    target = tmp_path / "locked" / ".novafabric"
    monkeypatch.setenv("NOVAFABRIC_HOME", str(target))
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
    real = os.mkdir

    def mkdir(path: Any, *args: Any, **kwargs: Any) -> None:
        if str(path).startswith(str(target.parent)):
            raise _denied(path)
        real(path, *args, **kwargs)

    monkeypatch.setattr(os, "mkdir", mkdir)
    return target


def _denied(path: Any) -> PermissionError:
    return PermissionError(errno.EACCES, os.strerror(errno.EACCES), str(path))


@pytest.mark.parametrize("args", [["init"], ["seal", "init"], ["capture", "true"]])
def test_the_first_commands_say_how_to_go_on(args: list[str], home: Path) -> None:
    result = CliRunner().invoke(app, args)

    text = " ".join(result.output.split())
    assert result.exit_code != 0, result.output
    assert "Permission denied" in text and WAY_OUT in text, result.output
    # Nobody passed -o, and with it the registry would still be unwritable.
    assert " -o" not in text.split("denied")[-1], result.output


def test_the_lineage_repair_step_comes_after_a_writable_home(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def fail(*_args: Any, **_kwargs: Any) -> None:
        raise _denied(home)

    monkeypatch.setattr("novafabric.lineage._importer.index_capsule_lineage", fail)
    monkeypatch.setattr("novafabric.lineage._writer.LineageWriter.infer", lambda self: [])
    finalize._emit_lineage(tmp_path, "run-1")

    assert f"{WAY_OUT} Then run `nova lineage import {tmp_path}`" in capsys.readouterr().err


def test_the_hint_is_only_for_an_unwritable_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "nf"))
    inside = tmp_path / "nf" / "keys"
    assert unwritable_home_hint(_denied(inside)) == WAY_OUT
    assert unwritable_home_hint(OSError(errno.EROFS, "read-only", str(tmp_path / "nf"))) == WAY_OUT
    assert unwritable_home_hint(_denied(tmp_path / "nf-other")) == ""
    assert unwritable_home_hint(OSError(errno.ENOSPC, "full", str(inside))) == ""
    assert unwritable_home_hint(PermissionError(errno.EACCES, "no path")) == ""
    assert unwritable_home_hint(None) == ""


def test_serve_without_the_flag_does_not_say_it_was_given() -> None:
    result = CliRunner().invoke(app, ["serve"])

    assert "you ran" not in result.output
    assert "starts only with `--experimental`" in result.output


def test_printed_commands_can_be_pasted_when_the_home_has_a_space(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "my home"
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    sealed = CliRunner().invoke(app, ["seal", "init"])
    assert sealed.exit_code == 0, sealed.output

    ca = f"--ca-bundle '{home}/keys/novaseal/ca.crt.pem'"
    assert ca in " ".join(sealed.output.split()), sealed.output
    assert ca in (home / "novaseal.yaml").read_text()

    capsule = tmp_path / "run"
    capsule.mkdir()
    refused = CliRunner().invoke(app, ["export-evidence", str(capsule), "--output", "x.zip"])
    assert f"--key '{home}/keys/signing_key.pem'" in " ".join(refused.output.split())
