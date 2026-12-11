"""``nova capture`` prints a masking error and a spans path as written, not as markup."""

from __future__ import annotations

import sys
from pathlib import Path

from typer.testing import CliRunner

from novafabric.cli.main import app

runner = CliRunner()

TAG = "x[/b]"


def _capture(tmp_path: Path, *options: str) -> tuple[int, str]:
    result = runner.invoke(
        app,
        ["capture", *options, "--", sys.executable, "-c", "pass"],
        env={"COLUMNS": "400", "NOVAFABRIC_SUGGEST": "0"},
    )
    assert result.exception is None or isinstance(result.exception, SystemExit), repr(
        result.exception
    )
    return result.exit_code, result.output


def test_masking_error_is_printed_as_written(tmp_path: Path) -> None:
    code, output = _capture(tmp_path, "--output-dir", str(tmp_path / "out"), "--masker", TAG)
    assert code == 2, output
    assert TAG in output


def test_otel_spans_path_is_printed_as_written(tmp_path: Path) -> None:
    base = tmp_path / TAG
    base.mkdir(parents=True)
    code, output = _capture(tmp_path, "--output-dir", str(base), "--emit-otel-genai")
    assert code == 0, output
    spans_line = next(line for line in output.splitlines() if "OTel GenAI spans:" in line)
    assert TAG in spans_line
