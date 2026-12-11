"""Non-UTF-8 input documents exit cleanly from the attestation, assurance and compliance CLIs.

Each command below reads one user-supplied JSON file and documents exit 2 on unreadable or
malformed input. A file that is not UTF-8 (here Latin-1 bytes behind a ``\\xff\\xfe`` prefix)
used to raise ``UnicodeDecodeError`` past the ``(JSONDecodeError, OSError)`` handler, so the user
got a traceback and exit 1 instead of exit 2 and a one-line error.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from click.testing import Result
from typer.testing import CliRunner

from novafabric.cli.export_compliance import export_compliance_app
from novafabric.cli.main import app

runner = CliRunner()

_NOT_UTF8 = b"\xff\xfe" + '{"case": {"case_id": "caf\xe9"}}'.encode("latin-1")

# (leading argv, trailing argv) around the document path, run against ``nova``.
_DOCUMENT_COMMANDS = [
    (["export-control-attestation"], []),
    (["export-public-disclosure"], []),
    (["eval", "cost"], []),
    (["assure-case"], []),
    (["assure-coverage"], []),
]

# ``nova export-compliance`` subcommands that load JSON through the shared ``_load_json``.
_COMPLIANCE_COMMANDS = [
    (["gpai53", "--model", "gpai-x", "--fields"], []),
    (["pmm", "--system", "s", "--findings"], ["--occurred-at", "2026-07-01"]),
    (["iso42001", "--catalog"], []),
]


def _flat(text: str) -> str:
    """Drop Rich panel borders and line wrapping so a wrapped message still matches."""
    return " ".join(re.sub(r"[│╭╮╰╯─]", " ", text).split())


def _assert_clean_non_utf8_exit(result: Result) -> None:
    assert result.exit_code == 2, result.output
    # exit 1 alone can hide a traceback; a clean exit is a SystemExit, never UnicodeDecodeError.
    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert "not UTF-8 text" in _flat(result.output), result.output


@pytest.mark.parametrize(("head", "tail"), _DOCUMENT_COMMANDS)
def test_document_commands_exit_two_on_non_utf8(
    tmp_path: Path, head: list[str], tail: list[str]
) -> None:
    doc = tmp_path / "doc.json"
    doc.write_bytes(_NOT_UTF8)

    result = runner.invoke(app, [*head, str(doc), *tail])

    _assert_clean_non_utf8_exit(result)


@pytest.mark.parametrize(("head", "tail"), _COMPLIANCE_COMMANDS)
def test_compliance_commands_exit_two_on_non_utf8(
    tmp_path: Path, head: list[str], tail: list[str]
) -> None:
    doc = tmp_path / "doc.json"
    doc.write_bytes(_NOT_UTF8)

    result = runner.invoke(export_compliance_app, [*head, str(doc), *tail])

    _assert_clean_non_utf8_exit(result)


@pytest.mark.parametrize(("head", "tail"), _DOCUMENT_COMMANDS)
def test_non_ascii_utf8_document_passes_the_read_step(
    tmp_path: Path, head: list[str], tail: list[str]
) -> None:
    # Edge: valid UTF-8 with non-ASCII text is read; the JSON array then fails the
    # "must be a JSON object" check, a different error from the encoding one.
    doc = tmp_path / "doc.json"
    doc.write_bytes('["caf\xe9"]'.encode())

    result = runner.invoke(app, [*head, str(doc), *tail])

    assert result.exit_code == 2, result.output
    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert "not UTF-8" not in _flat(result.output), result.output
    assert "JSON object" in _flat(result.output), result.output


def test_compliance_non_ascii_utf8_fields_still_render(tmp_path: Path) -> None:
    fields = tmp_path / "fields.json"
    fields.write_bytes(json.dumps({"general_description": "caf\xe9"}, ensure_ascii=False).encode())

    result = runner.invoke(
        export_compliance_app, ["gpai53", "--model", "gpai-x", "--fields", str(fields)]
    )

    assert result.exit_code == 0, result.output
    assert "revisions" in result.output


def test_compliance_malformed_json_keeps_its_existing_error(tmp_path: Path) -> None:
    fields = tmp_path / "fields.json"
    fields.write_text("{not json", encoding="utf-8")

    result = runner.invoke(
        export_compliance_app, ["gpai53", "--model", "gpai-x", "--fields", str(fields)]
    )

    assert result.exit_code == 2, result.output
    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert "could not read JSON" in _flat(result.output), result.output
    assert "not UTF-8" not in _flat(result.output), result.output
