"""Unreadable JSON input to ``nova toolschema`` exits ``2`` without a traceback."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app

runner = CliRunner()

BAD = {"not-utf8": b"\xff", "too-deep": b"[" * 100_000}


@pytest.mark.parametrize("raw", BAD.values(), ids=BAD.keys())
@pytest.mark.parametrize("which", ["document", "from-schema", "to-schema", "new-schema"])
def test_bad_json_input_exits_two(tmp_path: Path, which: str, raw: bytes) -> None:
    bad = tmp_path / "bad.json"
    bad.write_bytes(raw)
    good = tmp_path / "good.json"
    good.write_text('{"type": "object"}')
    doc = tmp_path / "calls.json"
    doc.write_text('{"tool_calls": [{"run_id": "r1", "arguments": {}}]}')
    if which == "document":
        args = ["impact", str(bad), "--new-schema", str(good)]
    elif which == "new-schema":
        args = ["impact", str(doc), "--new-schema", str(bad)]
    else:
        old, new = (bad, good) if which == "from-schema" else (good, bad)
        args = ["track", "--tool", "t", "--from-schema", str(old), "--to-schema", str(new)]
    result = runner.invoke(app, ["toolschema", *args])
    assert result.exception is None or isinstance(result.exception, SystemExit), repr(
        result.exception
    )
    assert result.exit_code == 2, result.output
