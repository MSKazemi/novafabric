"""A non-UTF-8 input document exits 2 from the three evidence renderers, not a traceback."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app

runner = CliRunner()

_NOT_UTF8 = b"\xff\xfe" + '{"model_id": "caf\xe9"}'.encode("latin-1")


@pytest.mark.parametrize(
    "command", ["export-model-risk", "export-part11", "export-rai-scorecard"]
)
def test_a_non_utf8_document_exits_2(tmp_path: Path, command: str) -> None:
    document = tmp_path / "doc.json"
    document.write_bytes(_NOT_UTF8)

    result = runner.invoke(app, [command, str(document)])

    assert result.exit_code == 2
    assert isinstance(result.exception, SystemExit)
    assert "not UTF-8" in " ".join(result.output.split())
