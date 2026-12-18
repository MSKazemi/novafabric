"""``nova redact`` never rewrites the redaction proof of a sealed capsule by default.

The seal records one SHA-256 per evidence file, so replacing ``redaction-proof.json``
(or any file the scan redacts) breaks ``nova verify``. The command refuses, changes
nothing, and rewrites only with ``--force-unseal``, saying that the seal no longer
matches.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.cli.main import app

runner = CliRunner()

_PROOF = json.dumps({"findings": [], "unsafe_skips": [], "proof_id": "original"})
_SECRET_LINE = json.dumps({"k": "AKIA" + "ABCDEFGHIJKLMNOP"}) + "\n"


def _sealed_capsule(tmp_path: Path) -> Path:
    cap = tmp_path / "cap"
    (cap / ".seal").mkdir(parents=True)
    (cap / ".seal" / "manifest.dsse").write_text("{}")
    (cap / "capsule.yaml").write_text(yaml.safe_dump({"run_id": "run-1"}))
    (cap / "redaction-proof.json").write_text(_PROOF)
    (cap / "trace.jsonl").write_text(_SECRET_LINE)
    return cap


def _snapshot(cap: Path) -> dict[str, bytes]:
    return {str(p.relative_to(cap)): p.read_bytes() for p in cap.rglob("*") if p.is_file()}


@pytest.mark.parametrize(
    "args",
    [
        [],
        ["--strategy-override", "aws-access-key:hash"],
        ["--clear-unsafe-skips"],
        ["--mark-unsafe-skip", "f1", "--rationale", "r"],
    ],
    ids=["rescan", "override", "clear-skips", "mark-skip"],
)
def test_a_sealed_capsule_is_refused_and_nothing_is_written(
    tmp_path: Path, args: list[str]
) -> None:
    cap = _sealed_capsule(tmp_path)
    before = _snapshot(cap)
    result = runner.invoke(app, ["redact", str(cap), *args])
    assert result.exit_code == 2, result.output
    assert "sealed" in result.output
    assert "--force-unseal" in result.output
    assert _snapshot(cap) == before


def test_force_unseal_rewrites_and_warns(tmp_path: Path) -> None:
    cap = _sealed_capsule(tmp_path)
    result = runner.invoke(app, ["redact", str(cap), "--force-unseal"])
    assert result.exit_code == 0, result.output
    assert "SEALED capsule was rewritten" in " ".join(result.output.split())
    assert json.loads((cap / "redaction-proof.json").read_text())["proof_id"] != "original"


def test_an_unsealed_capsule_is_rescanned_as_before(tmp_path: Path) -> None:
    cap = _sealed_capsule(tmp_path)
    (cap / ".seal" / "manifest.dsse").unlink()
    (cap / ".seal").rmdir()
    result = runner.invoke(app, ["redact", str(cap)])
    assert result.exit_code == 0, result.output
    assert "SEALED" not in result.output
    assert json.loads((cap / "redaction-proof.json").read_text())["proof_id"] != "original"
