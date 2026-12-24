"""A restore says so when its set never looked for legal holds (as v0.122.0 did not).

The set's own manifest decides: a current set always has a ``registries`` coverage row,
``included`` or ``absent``; an older one has none, and said nothing when it was made.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric.backup import create as create_mod
from novafabric.backup import create_backup, restore_backup
from novafabric.backup.coverage import collect_extended_components
from novafabric.cli.main import app
from novafabric.registry.store import get_connection, init_schema

runner = CliRunner()
_WARNING = "This backup does not cover legal holds"
#: Coverage rows that v0.122.0 did not write.
_LATER = {"registries", "legacy-holds", "home-stores-not-backed-up"}


def _old_collector(*args: Any, **kwargs: Any) -> list[Any]:
    found = collect_extended_components(*args, **kwargs)
    return [c for c in found if c.coverage.component not in _LATER]


@pytest.fixture()
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr("novafabric.backup.create.load_signing_profile", lambda: None)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
    monkeypatch.delenv("NOVAFABRIC_DB_PATH", raising=False)
    conn = get_connection(home / "registry.db")
    init_schema(conn)
    conn.close()
    return home


def _hold(home: Path) -> None:
    ledger = home / "registries" / "prod" / "holds.jsonl"
    ledger.parent.mkdir(parents=True)
    ledger.write_text("")


def _restore(archive: Path, target: Path) -> Any:
    return runner.invoke(
        app, ["restore", str(archive), "--home", str(target)], terminal_width=400
    )


def test_a_set_that_never_looked_for_holds_is_named_on_stderr(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _hold(home)
    monkeypatch.setattr(create_mod, "collect_extended_components", _old_collector)
    archive = create_backup(tmp_path / "old.tar.gz", home=home).archive_path

    result = _restore(archive, tmp_path / "new")

    assert result.exit_code == 0, result.output  # said, not refused
    said = " ".join(result.stderr.split())
    assert _WARNING in said
    for word in (
        "retention policies", "sessions/", "not on hold here", "replays/", "evidence/",
        "exported from the dashboard", "promote/",
    ):
        assert word in said
    assert _WARNING not in result.stdout
    assert "Restore complete" in result.stdout
    [notice] = restore_backup(archive, home=tmp_path / "api").notices
    assert _WARNING in notice


@pytest.mark.parametrize("with_holds", [True, False], ids=["included", "absent"])
def test_a_set_that_covered_registries_does_not_warn(
    home: Path, tmp_path: Path, with_holds: bool
) -> None:
    if with_holds:
        _hold(home)
    archive = create_backup(tmp_path / "set.tar.gz", home=home).archive_path

    result = _restore(archive, tmp_path / "new")

    assert result.exit_code == 0, result.output
    assert _WARNING not in " ".join(result.output.split())
    assert restore_backup(archive, home=tmp_path / "api").notices == []


def test_the_warning_is_also_printed_when_the_checks_fail(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.backup import restore as restore_mod
    from novafabric.backup.models import RestoreStepResult

    monkeypatch.setattr(create_mod, "collect_extended_components", _old_collector)
    archive = create_backup(tmp_path / "old.tar.gz", home=home).archive_path
    monkeypatch.setattr(
        restore_mod, "_verify_seal_log",
        lambda _home: RestoreStepResult(name="verify-seal-log", ok=False, detail="x"),
    )
    result = _restore(archive, tmp_path / "new")
    assert result.exit_code == 1, result.output
    assert _WARNING in " ".join(result.stderr.split())
