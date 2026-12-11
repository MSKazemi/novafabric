"""`nova label` prints stored and typed values literally, never as Rich markup.

The label tables and messages are Rich markup. A move reason is free text written by
whichever principal moved the label, so before the fix a reason of ``[/]`` made every
later ``nova label history`` crash with a ``MarkupError`` traceback, and a reason
wrapped in ``[conceal]`` hid part of the audit trail. The same applied to an asset
name or label typed on the command line and echoed back in an error.
"""
from __future__ import annotations

from pathlib import Path

import pytest
from rich.console import Console
from typer.testing import CliRunner

import novafabric.cli.label as label_cli
from novafabric.cli.main import app

runner = CliRunner()


@pytest.fixture(autouse=True)
def _isolated_registry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "nova-home"))
    monkeypatch.setenv("NOVAFABRIC_DB_PATH", str(tmp_path / "registry.db"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
    # Wide enough that no table cell wraps, so the literal text is one substring.
    monkeypatch.setattr(label_cli, "console", Console(width=200))


def _register(body: str) -> None:
    result = runner.invoke(app, ["prompt", "register", "triage", "--template", body])
    assert result.exit_code == 0, result.output


def _set(version: str, reason: str) -> None:
    result = runner.invoke(
        app,
        ["label", "set", "prompt:triage", "production", version, "--reason", reason],
    )
    assert result.exit_code == 0, result.output


def test_history_prints_a_bare_closing_tag_reason_instead_of_crashing() -> None:
    _register("v1 body")
    _set("1", "[/]")

    result = runner.invoke(app, ["label", "history", "prompt:triage"])

    assert result.exception is None, result.output
    assert result.exit_code == 0
    assert "[/]" in result.output


def test_history_does_not_let_a_reason_hide_text() -> None:
    _register("v1 body")
    _register("v2 body")
    _set("1", "ok")
    _set("2", "[conceal]hidden-note[/conceal]")

    result = runner.invoke(app, ["label", "history", "prompt:triage", "production"])

    assert result.exit_code == 0, result.output
    # Escaped: the tags themselves are printed, so the note cannot be concealed.
    assert "[conceal]hidden-note[/conceal]" in result.output
    assert "ok" in result.output


def test_history_plain_reason_is_unchanged() -> None:
    _register("v1 body")
    _set("1", "rollback: v2 regressed")

    result = runner.invoke(app, ["label", "history", "prompt:triage"])

    assert result.exit_code == 0
    assert "rollback: v2 regressed" in result.output
    assert "(unset) → 1" in result.output


def test_bad_label_name_with_markup_is_a_clean_exit_1() -> None:
    _register("v1 body")

    result = runner.invoke(app, ["label", "get", "prompt:triage", "[/]"])

    assert result.exit_code == 1
    # A clean exit, not a MarkupError traceback that also happens to exit 1.
    assert isinstance(result.exception, SystemExit)
    assert "[/]" in result.output
    # The rule in the error text used to be eaten as markup and print as "^*$".
    assert "^[a-z0-9][a-z0-9._-]*$" in result.output


def test_list_empty_message_echoes_the_asset_name_literally() -> None:
    result = runner.invoke(app, ["label", "list", "prompt:[bold]ghost"])

    assert result.exit_code == 0, result.output
    assert "'[bold]ghost'" in result.output


def test_describe_change_escapes_a_policy_path() -> None:
    text = label_cli._describe_change(
        {
            "protected": True,
            "base_required_approvals": 2,
            "required_approvals": 1,
            "policy_ref": "/etc/nova/[/]gate.rego",
        }
    )
    console = Console(width=200, record=True)
    console.print(text)

    assert "/etc/nova/[/]gate.rego" in console.export_text()
