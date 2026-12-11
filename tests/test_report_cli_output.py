"""``nova report --output``: write failures are named errors and paths print literally.

A directory, a missing parent or an unwritable ``--output`` used to end in a Python
traceback; a path or install hint holding ``[...]`` went through Rich markup, so
``[draft]`` vanished from the printed path, ``[/x]`` raised ``MarkupError`` after the file
had been written, and the PDF hint dropped ``[compliance]`` from the pip command.
"""
from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli import report as report_cli
from novafabric.cli.main import app
from novafabric.report.generator import _PDF_HINT

runner = CliRunner()


@pytest.fixture
def cli_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db = tmp_path / "test.db"
    monkeypatch.setenv("NOVAFABRIC_DB_PATH", str(db))
    return db


def _flat(text: str) -> str:
    """Rich folds long paths across lines; join them back for substring checks."""
    return text.replace("\n", "")


def test_report_is_written_as_utf8_bytes(
    cli_env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    content = "# Inventory\n| `modèle-✓` | `1.0.0` |\n"
    monkeypatch.setattr(report_cli, "generate_report", lambda _fmt: content)
    out = tmp_path / "inventory.md"
    result = runner.invoke(app, ["report", "-o", str(out)])
    assert result.exit_code == 0, result.output
    assert out.read_bytes() == content.encode("utf-8")
    assert "Report written to" in result.output


def test_a_bracketed_path_is_printed_literally(cli_env: Path, tmp_path: Path) -> None:
    out = tmp_path / "report[draft].md"
    result = runner.invoke(app, ["report", "-o", str(out)])
    assert result.exit_code == 0, result.output
    assert out.is_file()
    assert str(out) in _flat(result.output)


def test_a_closing_tag_in_the_path_does_not_crash_after_the_write(
    cli_env: Path, tmp_path: Path
) -> None:
    parent = tmp_path / "out["
    parent.mkdir()
    out = parent / "x].md"  # the path string contains "[/x]"
    assert "[/x]" in str(out)
    result = runner.invoke(app, ["report", "-o", str(out)])
    assert result.exception is None or isinstance(result.exception, SystemExit)
    assert result.exit_code == 0, result.output
    assert out.is_file()
    assert str(out) in _flat(result.output)


def test_output_that_is_a_directory_exits_1_without_a_traceback(
    cli_env: Path, tmp_path: Path
) -> None:
    target = tmp_path / "already-a-dir"
    target.mkdir()
    result = runner.invoke(app, ["report", "--format", "json", "-o", str(target)])
    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    assert "Cannot write the report to" in _flat(result.output)
    assert target.is_dir()


def test_output_under_a_missing_parent_exits_1(cli_env: Path, tmp_path: Path) -> None:
    out = tmp_path / "no-such-dir" / "inventory.html"
    result = runner.invoke(app, ["report", "--format", "html", "-o", str(out)])
    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    assert "Cannot write the report to" in _flat(result.output)
    assert not out.exists()
    assert not out.parent.exists()


def test_pdf_write_failure_exits_1(
    cli_env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(report_cli, "generate_report_pdf", lambda: b"%PDF-1.7 stub")
    target = tmp_path / "pdf-dir"
    target.mkdir()
    result = runner.invoke(app, ["report", "--format", "pdf", "-o", str(target)])
    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    assert "Cannot write the report to" in _flat(result.output)


def test_pdf_bytes_are_written_unchanged(
    cli_env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf = b"%PDF-1.7\n\xff\xfe binary"
    monkeypatch.setattr(report_cli, "generate_report_pdf", lambda: pdf)
    out = tmp_path / "inventory.pdf"
    result = runner.invoke(app, ["report", "--format", "pdf", "-o", str(out)])
    assert result.exit_code == 0, result.output
    assert out.read_bytes() == pdf


def test_pdf_install_hint_keeps_the_extra_name(
    cli_env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _missing() -> bytes:
        raise RuntimeError(_PDF_HINT)

    monkeypatch.setattr(report_cli, "generate_report_pdf", _missing)
    out = tmp_path / "inventory.pdf"
    result = runner.invoke(app, ["report", "--format", "pdf", "-o", str(out)])
    assert result.exit_code == 1
    assert "novafabric[compliance]" in _flat(result.output)
    assert not out.exists()
