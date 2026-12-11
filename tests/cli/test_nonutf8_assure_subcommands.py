"""Non-UTF-8 input files exit cleanly from the ``nova assure-*`` subcommands (ADR-0147).

Each subcommand below reads one user-supplied JSON file and exits 2 on unreadable or malformed
input. A file that is not UTF-8 (here Latin-1 bytes behind a ``\\xff\\xfe`` prefix) used to raise
``UnicodeDecodeError`` past the ``(OSError, JSONDecodeError)`` handler, so the user got a
traceback and exit 1 instead of exit 2 and a one-line error.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app

runner = CliRunner()

_NOT_UTF8 = b"\xff\xfe" + '{"metric": "caf\xe9", "baseline": [1], "window": [1]}'.encode("latin-1")


def _argv(name: str, doc: Path, capsule_dir: Path) -> list[str]:
    return {
        "alarm": ["assure-alarm", "check", "--window", str(doc)],
        "canary": ["assure-canary", "record", "--run", str(doc)],
        "impact": ["assure-impact", "report", "--corpus", str(doc)],
        "run": ["assure-run", "check", "--attestation", str(doc), "--now", "2026-12-11T00:00:00Z"],
        "baseline": [
            "assure-baseline",
            "verify",
            "--pin",
            str(doc),
            "--capsule",
            str(capsule_dir),
            "--run",
            "r1",
        ],
    }[name]


_COMMANDS = ["alarm", "canary", "impact", "run", "baseline"]


def _flat(text: str) -> str:
    """Collapse Rich's line wrapping so a message split across lines still matches."""
    return " ".join(text.split())


def _capsule_dir(tmp_path: Path) -> Path:
    cap = tmp_path / "cap"
    cap.mkdir()
    return cap


@pytest.mark.parametrize("name", _COMMANDS)
def test_non_utf8_input_exits_two_without_traceback(tmp_path: Path, name: str) -> None:
    doc = tmp_path / "doc.json"
    doc.write_bytes(_NOT_UTF8)

    result = runner.invoke(app, _argv(name, doc, _capsule_dir(tmp_path)))

    assert result.exit_code == 2, result.output
    # exit 1 alone can hide a traceback; a clean exit is a SystemExit, never UnicodeDecodeError.
    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert "not UTF-8 text" in _flat(result.output), result.output


@pytest.mark.parametrize("name", _COMMANDS)
def test_non_ascii_utf8_input_passes_the_read_step(tmp_path: Path, name: str) -> None:
    # Edge: valid UTF-8 with non-ASCII text is read; the JSON array then fails the
    # "must be a JSON object" check, a different error from the encoding one.
    doc = tmp_path / "doc.json"
    doc.write_bytes('["caf\xe9"]'.encode())

    result = runner.invoke(app, _argv(name, doc, _capsule_dir(tmp_path)))

    assert result.exit_code == 2, result.output
    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert "not UTF-8" not in _flat(result.output), result.output
    assert "JSON object" in _flat(result.output), result.output


@pytest.mark.parametrize("name", _COMMANDS)
def test_malformed_json_keeps_its_existing_error(tmp_path: Path, name: str) -> None:
    doc = tmp_path / "doc.json"
    doc.write_text("{not json", encoding="utf-8")

    result = runner.invoke(app, _argv(name, doc, _capsule_dir(tmp_path)))

    assert result.exit_code == 2, result.output
    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert "Could not read" in _flat(result.output), result.output
    assert "not UTF-8" not in _flat(result.output), result.output
