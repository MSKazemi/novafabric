"""``nova redact`` checks the redaction proof it reads and replaces it in place."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.cli.main import app

runner = CliRunner()


def _capsule(tmp_path: Path) -> Path:
    cap = tmp_path / "cap"
    cap.mkdir()
    (cap / "capsule.yaml").write_text(yaml.safe_dump({"run_id": "run-1"}))
    return cap


@pytest.mark.parametrize(
    "content",
    [
        "{}",
        "[]",
        "not json",
        '{"findings": "x"}',
        '{"findings": [1]}',
        '{"findings": [{}]}',
        '{"findings": [], "unsafe_skips": 1}',
    ],
)
def test_an_unusable_proof_is_refused(tmp_path: Path, content: str) -> None:
    cap = _capsule(tmp_path)
    proof = cap / "redaction-proof.json"
    proof.write_text(content)
    result = runner.invoke(
        app, ["redact", str(cap), "--mark-unsafe-skip", "f1", "--rationale", "r"]
    )
    assert result.exit_code == 2, result.output
    assert isinstance(result.exception, SystemExit)
    assert "redaction-proof.json" in result.output
    assert proof.read_text() == content


@pytest.mark.parametrize(
    "args",
    [["--clear-unsafe-skips"], [], ["--mark-unsafe-skip", "f1", "--rationale", "r"]],
)
def test_a_linked_proof_is_not_followed(tmp_path: Path, args: list[str]) -> None:
    cap = _capsule(tmp_path)
    outside = tmp_path / "outside.json"
    original = json.dumps({"findings": [], "unsafe_skips": []})
    outside.write_text(original)
    (cap / "redaction-proof.json").symlink_to(outside)
    result = runner.invoke(app, ["redact", str(cap), *args])
    assert result.exit_code == 2, result.output
    assert outside.read_text() == original


def test_a_rescan_that_skips_the_old_proof_replaces_the_link(tmp_path: Path) -> None:
    cap = _capsule(tmp_path)
    outside = tmp_path / "outside.json"
    outside.write_text("keep me")
    proof = cap / "redaction-proof.json"
    proof.symlink_to(outside)
    result = runner.invoke(
        app,
        ["redact", str(cap), "--clear-unsafe-skips",
         "--strategy-override", "openai-api-key:mask"],
    )
    assert result.exit_code == 0, result.output
    assert outside.read_text() == "keep me"
    assert not proof.is_symlink()
    assert json.loads(proof.read_text())["capsule_run_id"] == "run-1"
