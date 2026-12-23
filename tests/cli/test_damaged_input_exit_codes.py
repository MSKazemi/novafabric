"""A damaged or missing input is an error: no traceback, no report of success."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app

runner = CliRunner()


def test_export_blob_refuses_a_missing_capsule_dir(tmp_path: Path) -> None:
    dest = tmp_path / "out"

    result = runner.invoke(
        app,
        ["export-blob", "--dest", str(dest), "--capsule-dir", str(tmp_path / "missing")],
    )

    assert result.exit_code == 1, result.output
    assert "Error:" in result.output
    assert not dest.exists()


def test_kg_audit_of_a_missing_store_is_not_a_clean_audit(tmp_path: Path) -> None:
    pytest.importorskip("kuzu")
    path = tmp_path / "missing.kuzu"

    result = runner.invoke(app, ["kg", "audit", "--path", str(path)])

    assert result.exit_code == 1, result.output
    assert "No issues detected" not in result.output
    assert not path.exists()


def test_usage_reconcile_refuses_a_missing_capsule_dir(tmp_path: Path) -> None:
    result = runner.invoke(
        app,
        [
            "server", "usage", "reconcile", "--apply",
            "--capsule-dir", str(tmp_path / "missing"),
            "--db-path", str(tmp_path / "usage.db"),
        ],
    )

    assert result.exit_code == 1, result.output
    assert "not a directory" in result.output
    assert not (tmp_path / "usage.db").exists()


@pytest.mark.parametrize("content", [b"{not: [yaml\n", bytes(range(256))])
def test_redact_reports_a_damaged_capsule_yaml(tmp_path: Path, content: bytes) -> None:
    (tmp_path / "capsule.yaml").write_bytes(content)

    result = runner.invoke(app, ["redact", str(tmp_path)])

    assert result.exit_code == 2, result.output
    assert isinstance(result.exception, SystemExit)
    assert not (tmp_path / "redaction-proof.json").exists()


@pytest.mark.parametrize("content", [None, b"", b"{not: [yaml\n", b"- 1\n", bytes(range(256))])
def test_hipaa_proof_needs_a_readable_manifest(tmp_path: Path, content: bytes | None) -> None:
    capsule = tmp_path / "cap"
    capsule.mkdir()
    if content is not None:
        (capsule / "capsule.yaml").write_bytes(content)
    out = tmp_path / "proof.json"

    result = runner.invoke(app, ["export-hipaa-proof", str(capsule), "--output", str(out)])

    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit)
    assert not out.exists()
