"""A path a command takes as an argument, or chooses itself, is checked like a named output."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app

from .test_library_exporters_leave_sealed_files import _state, _verify
from .test_no_write_path_overwrites_a_sealed_file import _capture
from .test_replay_capsule_verifies_when_sealed import (  # noqa: F401 -- fixtures
    _isolated,
    sealing,
)

runner = CliRunner()


def _card(tmp_path: Path) -> Path:
    """An unsigned eval card outside every capsule."""
    card = tmp_path / "card.json"
    made = runner.invoke(
        app,
        ["eval", "card", "new", "--source", "code", "--card-id", "c", "--name", "c",
         "--out", str(card)],
    )
    assert made.exit_code == 0, made.output
    return card


@pytest.mark.usefixtures("sealing")
def test_signing_a_card_in_place_does_not_rewrite_a_sealed_file(tmp_path: Path) -> None:
    card = _card(tmp_path)
    code = (
        "import os, shutil; shutil.copy("
        f"{str(card)!r}, os.path.join(os.environ['NOVAFABRIC_CAPSULE_DIR'], 'card.json'))"
    )
    capsule = _capture(tmp_path, code)
    before = _state(capsule)

    result = runner.invoke(
        app,
        ["eval", "card", "sign", str(capsule / "card.json"), "--identity", "signer"],
        terminal_width=400,
    )

    assert result.exit_code == 2, result.output
    assert "Nothing was written" in " ".join(result.output.replace("│", " ").split())
    assert _state(capsule) == before and _verify(capsule) == 0


@pytest.mark.usefixtures("sealing")
def test_a_default_output_in_a_sealed_capsule_is_said(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened = runner.invoke(
        app,
        ["incident", "open", "--title", "t", "--classification", "other", "--severity", "low",
         "--occurred-at", "2026-01-01T00:00:00Z"],
    )
    assert opened.exit_code == 0, opened.output
    found = re.search(r"inc-[0-9a-f]+", opened.output)
    assert found, opened.output
    incident_id = found.group(0)
    capsule = _capture(tmp_path)
    monkeypatch.chdir(capsule)

    result = runner.invoke(app, ["incident", "export", incident_id, "--format", "aim"])

    assert result.exit_code == 0, result.output
    assert result.stderr.count("the seal does not cover") == 1, result.stderr
    assert _verify(capsule) == 0
