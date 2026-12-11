"""Non-UTF-8 input documents exit cleanly from the public-sector export commands.

Each command below reads one user-supplied JSON document and documents exit 2 on unreadable or
malformed input. A document that is not UTF-8 (here Latin-1 bytes behind a ``\\xff\\xfe`` prefix)
used to raise ``UnicodeDecodeError`` past the ``(JSONDecodeError, OSError)`` handler, so the user
got a traceback and exit 1 instead of the documented exit 2 and a one-line error.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app

runner = CliRunner()

_COMMANDS = [
    "export-accessibility-claim",
    "export-election-disclosure",
    "export-foia",
    "export-public-incident",
    "export-transparency-register",
    "export-citizen-explanation",
    "export-public-annex-viii",
]

_NOT_UTF8 = b"\xff\xfe" + '{"capsule_root": "caf\xe9", "decision_ref": "r"}'.encode("latin-1")


def _flat(text: str) -> str:
    """Collapse Rich's line wrapping so a message split across lines still matches."""
    return " ".join(text.split())


@pytest.mark.parametrize("command", _COMMANDS)
def test_non_utf8_document_exits_two_without_traceback(tmp_path: Path, command: str) -> None:
    doc = tmp_path / "doc.json"
    doc.write_bytes(_NOT_UTF8)

    result = runner.invoke(app, [command, str(doc)])

    assert result.exit_code == 2, result.output
    # exit 1 alone can hide a traceback; a clean exit is a SystemExit, never UnicodeDecodeError.
    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert "not UTF-8 text" in _flat(result.output), result.output


@pytest.mark.parametrize("command", _COMMANDS)
def test_non_ascii_utf8_document_passes_the_read_step(tmp_path: Path, command: str) -> None:
    # Edge: valid UTF-8 with non-ASCII text is read; the JSON array then fails the
    # "must be a JSON object" check, which is a different error than the encoding one.
    doc = tmp_path / "doc.json"
    doc.write_bytes('["caf\xe9"]'.encode())

    result = runner.invoke(app, [command, str(doc)])

    assert result.exit_code == 2, result.output
    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert "not UTF-8" not in _flat(result.output), result.output
    assert "JSON object" in _flat(result.output), result.output


@pytest.mark.parametrize("command", _COMMANDS)
def test_malformed_json_keeps_its_existing_error(tmp_path: Path, command: str) -> None:
    doc = tmp_path / "doc.json"
    doc.write_text("{not json", encoding="utf-8")

    result = runner.invoke(app, [command, str(doc)])

    assert result.exit_code == 2, result.output
    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert "Could not read document" in _flat(result.output), result.output
    assert "not UTF-8" not in _flat(result.output), result.output
