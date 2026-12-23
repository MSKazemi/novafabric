"""A backup says which capsule files its deny-filter left out.

Key material and secret files never enter a set, and a capsule may hold a file
with such a name (``outputs/server.key``). The set used to drop it and report
``capsules: included``, so the loss showed only after a restore.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.backup import create_backup
from novafabric.cli.main import app
from novafabric.registry.store import get_connection, init_schema

runner = CliRunner()
ROW = "capsule-files-excluded"


@pytest.fixture(autouse=True)
def _env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("novafabric.backup.create.load_signing_profile", lambda: None)
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))


def _home(tmp_path: Path, *files: str) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    conn = get_connection(home / "registry.db")
    init_schema(conn)
    conn.close()
    for rel in ("capsule.yaml", *files):
        path = home / "capsules" / "run1" / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x")
    return home


def test_left_out_capsule_files_are_named(tmp_path: Path) -> None:
    home = _home(tmp_path, "outputs/server.key", "outputs/keys/index.json", "outputs/a.txt")

    manifest = create_backup(tmp_path / "set.tar.gz", home=home).manifest

    [row] = [c for c in manifest.coverage if c.component == ROW]
    assert row.status == "excluded"
    assert row.detail is not None
    assert row.detail.startswith("2 file(s)")
    assert "capsules/run1/outputs/server.key" in row.detail
    assert "capsules/run1/outputs/keys/index.json" in row.detail
    assert not any(m.path.endswith(("server.key", "index.json")) for m in manifest.members)


def test_no_row_when_nothing_is_left_out(tmp_path: Path) -> None:
    home = _home(tmp_path, "outputs/a.txt")

    manifest = create_backup(tmp_path / "set.tar.gz", home=home).manifest

    assert [c for c in manifest.coverage if c.component == ROW] == []


def test_cli_prints_a_left_out_name_as_text(tmp_path: Path) -> None:
    home = _home(tmp_path, "outputs/[bold].key")

    result = runner.invoke(
        app,
        ["backup", "create", "--home", str(home), "-o", str(tmp_path / "set.tar.gz")],
        env={"COLUMNS": "400"},
    )

    assert result.exit_code == 0, result.output
    assert ROW in result.output
    assert "[bold].key" in result.output
