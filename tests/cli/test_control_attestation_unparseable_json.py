"""``nova export-control-attestation`` exits 2 on a JSON document it cannot parse.

Besides malformed JSON and non-UTF-8 text, ``json.loads`` raises a plain
``ValueError`` for an integer longer than Python's int-string digit limit (4300 by
default) and ``RecursionError`` for arrays nested too deep. Both are reported as a
one-line "Could not read document" error with exit 2.
"""

from __future__ import annotations

import re
from pathlib import Path

from click.testing import Result
from typer.testing import CliRunner

from novafabric.cli.main import app

runner = CliRunner()


def _flat(text: str) -> str:
    return " ".join(re.sub(r"[│╭╮╰╯─]", " ", text).split())


def _run(tmp_path: Path, text: str) -> Result:
    path = tmp_path / "ctrl.json"
    path.write_text(text, encoding="utf-8")
    return runner.invoke(app, ["export-control-attestation", str(path)])


def _assert_clean_exit_2(result: Result) -> None:
    assert result.exit_code == 2, result.output
    assert isinstance(result.exception, SystemExit), result.exception
    assert "Could not read document" in _flat(result.output)


def test_an_integer_past_the_digit_limit_exits_2(tmp_path: Path) -> None:
    _assert_clean_exit_2(_run(tmp_path, '{"capsule_root": "r", "n": ' + "9" * 5000 + "}"))


def test_nesting_too_deep_exits_2(tmp_path: Path) -> None:
    _assert_clean_exit_2(_run(tmp_path, "[" * 100_000 + "]" * 100_000))


def test_malformed_json_still_exits_2(tmp_path: Path) -> None:
    _assert_clean_exit_2(_run(tmp_path, '{"capsule_root": '))


def test_a_long_integer_within_the_limit_is_read(tmp_path: Path) -> None:
    result = _run(tmp_path, '{"capsule_root": "r", "n": ' + "9" * 100 + "}")
    assert result.exit_code == 0, result.output
