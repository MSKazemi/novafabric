"""``nova eval export-inspect`` names a score log line it cannot read."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app


@pytest.mark.parametrize("name", ["log.json", "log.eval"])
def test_a_corrupt_score_log_is_refused_by_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    capsule = tmp_path / "cap"
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text("run_id: r\n")
    (capsule / "scores.jsonl").write_text('{"a": 1}\n')
    output = tmp_path / name

    result = CliRunner().invoke(app, ["eval", "export-inspect", str(capsule), "-o", str(output)])

    assert result.exit_code == 2, result.output
    assert "invalid Score record" in result.output
    assert not output.exists()
