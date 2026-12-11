"""Markup-shaped values print literally in sweep-2 commands (novafabric.cli._markup).

Before the sweep these commands pasted a user path or argument straight into a Rich
markup string: ``[/x]`` raised ``MarkupError`` (a traceback, which CliRunner also
reports as exit 1) and ``[link=...]`` turned into a hidden hyperlink. Each case
asserts the documented exit code, that the exit is a clean ``SystemExit`` rather than
an exception, and that the value appears verbatim in the output.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app

runner = CliRunner()

CLOSING_TAG = "[/x]"
LINK_TAG = "[link=http://e]x"


@pytest.fixture(autouse=True)
def _in_tmp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Relative arguments keep the printed line short, so Rich never wraps it.
    monkeypatch.chdir(tmp_path)


def _assert_clean_exit(result, code: int, literal: str) -> None:  # type: ignore[no-untyped-def]
    assert result.exit_code == code, result.output
    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert literal in result.output, result.output


def test_ledger_verify_prints_a_bad_capsule_ref_literally() -> None:
    result = runner.invoke(app, ["ledger", "verify", CLOSING_TAG])
    _assert_clean_exit(result, 1, f"Not a valid capsule directory: {CLOSING_TAG}")


def test_export_system_card_prints_a_bad_capsule_path_literally() -> None:
    # The argument is declared exists=True, so Click refuses a missing path with
    # its usage error (exit 2) before the command runs; the path must still print.
    result = runner.invoke(app, ["export-system-card", CLOSING_TAG])
    _assert_clean_exit(result, 2, CLOSING_TAG)


def test_export_rocrate_prints_a_missing_capsule_path_literally() -> None:
    result = runner.invoke(app, ["export-rocrate", CLOSING_TAG])
    _assert_clean_exit(result, 1, f"Capsule directory not found: {CLOSING_TAG}")


def test_lineage_store_migrate_prints_a_missing_parquet_path_literally() -> None:
    source = f"edges{CLOSING_TAG}.parquet"
    result = runner.invoke(app, ["lineage-store", "migrate", source])
    _assert_clean_exit(result, 1, f"Parquet file not found: {source}")


def test_lineage_store_profile_does_not_render_a_link_from_the_target() -> None:
    result = runner.invoke(app, ["lineage-store", "profile", "--target", LINK_TAG])
    _assert_clean_exit(result, 1, f"Unknown target '{LINK_TAG}'")
