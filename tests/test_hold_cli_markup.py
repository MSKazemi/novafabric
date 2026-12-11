"""``nova hold list`` / ``release`` print ledger text literally, never as Rich markup.

A hold id or ``created_at`` read from a hand-edited or legacy ``holds.jsonl`` went into
the table unescaped: ``[/x]`` raised ``rich.errors.MarkupError`` (a traceback, so the
operator could not list the holds blocking their deletes) and ``[bold]`` silently
vanished from the id shown. The ``__corrupt__:<registry>`` id of a damaged ledger
carries the registry name, which may contain brackets.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric._paths import legal_holds_root
from novafabric.cli.main import app

runner = CliRunner()


def _ledger(registry: str, *lines: str) -> Path:
    path = legal_holds_root() / registry / "holds.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")
    return path


def _hold(hold_id: str, created_at: str = "2026-12-01T00:00:00+00:00") -> str:
    return json.dumps(
        {
            "hold_id": hold_id,
            "registry": "r",
            "reason": "audit",
            "duration_days": None,
            "created_at": created_at,
            "released_at": None,
        }
    )


@pytest.fixture(autouse=True)
def _isolated_audit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))


def test_closing_tag_in_hold_id_is_listed_not_a_crash() -> None:
    _ledger("r", _hold("hold-[/x]"))
    result = runner.invoke(app, ["hold", "list", "r"])
    assert result.exit_code == 0, result.output
    assert result.exception is None
    assert "hold-[/x]" in result.output


def test_open_tag_in_hold_id_is_shown_verbatim() -> None:
    _ledger("r", _hold("hold-[bold]x"))
    result = runner.invoke(app, ["hold", "list", "r"])
    assert result.exit_code == 0, result.output
    assert "hold-[bold]x" in result.output


def test_markup_in_created_at_is_listed_not_a_crash() -> None:
    _ledger("r", _hold("hold-plain", created_at="[/c]2026-12-01"))
    result = runner.invoke(app, ["hold", "list", "r"])
    assert result.exit_code == 0, result.output
    assert "[/c]2026-12-01" in result.output


def test_corrupt_ledger_of_bracketed_registry_shows_whole_id() -> None:
    _ledger("reg[bold]", "{not json")
    result = runner.invoke(app, ["hold", "list", "reg[bold]"])
    assert result.exit_code == 0, result.output
    assert "__corrupt__:reg[bold]" in result.output


def test_plain_hold_still_listed() -> None:
    _ledger("r", _hold("hold-0123abcd"))
    result = runner.invoke(app, ["hold", "list", "r"])
    assert result.exit_code == 0, result.output
    assert "hold-0123abcd" in result.output
    assert "2026-12-01T00:00:00" in result.output


def test_release_prints_the_id_verbatim() -> None:
    _ledger("r", _hold("hold-[bold]y"))
    result = runner.invoke(app, ["hold", "release", "hold-[bold]y"])
    assert result.exit_code == 0, result.output
    assert "Released hold:" in result.output
    assert "hold-[bold]y" in result.output
