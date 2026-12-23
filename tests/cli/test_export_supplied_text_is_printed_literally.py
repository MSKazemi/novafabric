"""Export reports print supplied text as given, not as Rich markup."""

from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from novafabric.cli.main import app


def _foia(tmp_path: Path, record_index: list[str]) -> str:
    document = tmp_path / "foia.json"
    document.write_text(
        json.dumps({"decision_ref": "case [b] 7", "record_index": record_index}),
        encoding="utf-8",
    )
    result = CliRunner().invoke(app, ["export-foia", str(document)])
    assert result.exit_code == 0, result.output
    return result.output


def test_bracketed_words_are_not_dropped_and_a_closing_tag_does_not_crash(
    tmp_path: Path,
) -> None:
    output = _foia(tmp_path, ["memo [draft] v2", "note [/x]"])
    assert "case [b] 7" in output
    assert "memo [draft] v2" in output
    assert "note [/x]" in output


def test_plain_text_is_unchanged(tmp_path: Path) -> None:
    output = _foia(tmp_path, ["memo v2"])
    assert "0. memo v2" in output
    assert "\\" not in output
