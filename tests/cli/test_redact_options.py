"""``nova redact`` rejects overrides it cannot apply and describes what it does."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.cli.main import app

runner = CliRunner()


@pytest.mark.parametrize(
    "override", ["pii-email:drop", "openai-api-key:erase", "no-colon"]
)
def test_an_override_that_cannot_apply_is_rejected(tmp_path: Path, override: str) -> None:
    cap = tmp_path / "cap"
    cap.mkdir()
    (cap / "capsule.yaml").write_text(yaml.safe_dump({"run_id": "run-1"}))
    result = runner.invoke(app, ["redact", str(cap), "--strategy-override", override])
    assert result.exit_code == 2, result.output
    assert isinstance(result.exception, SystemExit)
    assert not (cap / "redaction-proof.json").exists()


def test_help_describes_secret_redaction_only() -> None:
    result = runner.invoke(app, ["redact", "--help"])
    assert result.exit_code == 0, result.output
    assert "secrets" in result.output
    for claim in ("PII", "signed", "NOVA_PII_PEPPER"):
        assert claim not in result.output
