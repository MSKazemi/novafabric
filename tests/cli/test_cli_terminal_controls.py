"""Recorded text printed by the CLI cannot send sequences to the terminal."""

from __future__ import annotations

import io
import json
import re
from pathlib import Path

from rich.console import Console
from typer.testing import CliRunner

from novafabric._oneline import printable
from novafabric.cli._markup import safe
from novafabric.cli.main import app

#: ESC sequences, BEL, a lone CR and the 8-bit CSI.
HOSTILE = "a\x1b[2J\x1b]0;owned\x07b\rc\x9bd"
SHOWN = "a\\x1b[2J\\x1b]0;owned\\x07b\\rc\\x9bd"
SRC = Path(__file__).resolve().parents[2] / "src" / "novafabric"


def _render(text: str) -> str:
    out = io.StringIO()
    Console(file=out, width=200, color_system=None).print(text, highlight=False)
    return out.getvalue()


def test_printable_spells_control_characters() -> None:
    assert printable(HOSTILE) == SHOWN
    assert printable("\ud800") == "\\ud800"


def test_printable_leaves_normal_text_unchanged() -> None:
    text = "one\ttwo\nthree [x] \\n caf\u00e9 \u0645\u06cc\u200c\u0634\u0648\u062f \U0001f469\u200d\U0001f4bb"
    assert printable(text) == text
    assert printable("one\r\ntwo") == "one\ntwo"


def test_printable_spells_bidi_controls_but_not_marks_or_joiners() -> None:
    for code in (*range(0x202A, 0x202F), *range(0x2066, 0x206A)):
        assert printable(chr(code)) == f"\\u{code:04x}"
    kept = "\u200e\u200f\u200c\u200d \u05e9\u05dc\u05d5\u05dd \u0633\u0644\u0627\u0645"
    assert printable(kept) == kept


def test_safe_blocks_controls_and_markup() -> None:
    assert _render(safe(HOSTILE)) == SHOWN + "\n"
    assert _render(safe("x\x1b[/red]\ny")) == "x\\x1b[/red]\ny\n"


def test_events_table_escapes_recorded_values(tmp_path: Path) -> None:
    log = tmp_path / "events.jsonl"
    record = {
        "occurred_at": "2026-01-01T00:00:00Z",
        "type": HOSTILE,
        "subject": {"kind": "run", "ref": "r1"},
    }
    log.write_text(json.dumps(record) + "\n", encoding="utf-8")

    # color=True: click would otherwise strip ESC sequences itself, as for a pipe.
    result = CliRunner().invoke(app, ["events", "tail", "--log", str(log)], color=True)

    assert result.exit_code == 0, result.output
    assert SHOWN in result.output
    assert not {"\x1b", "\x07", "\x9b"} & set(result.output)


def test_no_module_uses_the_rich_escape_that_keeps_controls() -> None:
    pattern = re.compile(r"^\s*from rich\.markup import .*\bescape\b", re.M)
    users = [
        p.relative_to(SRC).as_posix()
        for p in SRC.rglob("*.py")
        if pattern.search(p.read_text(encoding="utf-8"))
    ]
    assert users == ["cli/_markup.py"]
