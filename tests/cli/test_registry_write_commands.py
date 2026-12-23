"""Registry commands that write: their exit code and message match what happened."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.cli.suggest_register import SuggestionEngine
from novafabric.registry.service import list_assets, register_asset
from novafabric.registry.suggestion_engine import RegistrationSuggestion
from novafabric.spec.validator import validate_spec

runner = CliRunner()

_SPEC = "novafabric_spec_version: '1'\nasset_type: tool\nname: {name}\nversion: {version}\n"


@pytest.fixture(autouse=True)
def _home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("VISUAL", raising=False)
    monkeypatch.chdir(tmp_path)


def _suggest(monkeypatch: pytest.MonkeyPatch, version: str) -> None:
    suggestion = RegistrationSuggestion(
        asset_type="tool",
        detected_name="finder",
        detected_version="1.0.0",
        confidence=0.9,
        call_count=1,
        evidence=[],
        draft_spec_yaml=_SPEC.format(name="finder", version=version),
        warnings=[],
    )
    monkeypatch.setattr(
        SuggestionEngine, "analyze_recent", lambda self, *a, **k: [suggestion]
    )


def test_interactive_suggest_register_exits_1_when_a_registration_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _suggest(monkeypatch, "not-a-version")

    result = runner.invoke(
        app, ["suggest-register", "-o", str(tmp_path / "drafts")], input="y\n"
    )

    assert result.exit_code == 1, result.output
    assert "1 failed" in result.output


def test_an_editor_given_with_arguments_edits_the_draft_that_is_registered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _suggest(monkeypatch, "1.0.0")
    editor = tmp_path / "editor.py"
    editor.write_text(
        "import pathlib, sys\n"
        "draft = pathlib.Path(sys.argv[-1])\n"
        "draft.write_text(draft.read_text() + 'description: edited\\n')\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("EDITOR", f"{sys.executable} {editor}")

    result = runner.invoke(
        app, ["suggest-register", "-o", str(tmp_path / "drafts")], input="e\ny\n"
    )

    assert result.exit_code == 0, result.output
    assert "edited" in list_assets(None, None)[0]["spec_json"]


def test_the_first_registry_write_can_be_an_asset_comment() -> None:
    subject = "asset://tool/thing@1.0.0"
    added = runner.invoke(
        app, ["comment", "add", "--subject", subject, "--kind", "asset", "--body", "hi"]
    )
    listed = runner.invoke(app, ["comment", "list", "--subject", subject])

    assert added.exit_code == 0, added.output
    assert "hi" in listed.output


def test_listing_comments_on_a_new_registry_is_empty_not_a_crash() -> None:
    listed = runner.invoke(app, ["comment", "list", "--subject", "asset://tool/thing@1.0.0"])

    assert listed.exit_code == 0, listed.output
    assert "(no comments)" in listed.output


def test_unregister_reports_success_for_a_name_that_looks_like_markup(
    tmp_path: Path,
) -> None:
    spec = tmp_path / "spec.yaml"
    spec.write_text(_SPEC.format(name="'thing[/x]'", version="1.0.0"), encoding="utf-8")
    register_asset(validate_spec(spec), spec)

    result = runner.invoke(app, ["unregister", "thing[/x]@1.0.0", "--yes"])

    assert result.exit_code == 0, result.output
    assert "thing[/x]@1.0.0" in result.output
    assert list_assets(None, None) == []
