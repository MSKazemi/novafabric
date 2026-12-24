"""A restore says so when its set never looked for legal holds (as v0.122.0 did not).

The set's own manifest decides: a current set always has a ``registries`` coverage row,
``included`` or ``absent``; an older one has none, and said nothing when it was made. A current
set may also say itself that it left holds out (``legacy-holds: skipped``); the restore repeats it.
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


_LEFT_OUT = "This backup left out legal holds"


def _legacy_hold(root: Path) -> Path:
    ledger = root / ".novafabric" / "registries" / "prod" / "holds.jsonl"
    ledger.parent.mkdir(parents=True)
    ledger.write_text("")
    return ledger.parent.parent


def test_a_set_that_left_out_legacy_holds_says_so_again(home: Path, tmp_path: Path) -> None:
    """The backup named them in its coverage table; whoever restores may never have seen it."""
    _hold(home)
    legacy = _legacy_hold(tmp_path)
    archive = create_backup(tmp_path / "set.tar.gz", home=home).archive_path

    result = _restore(archive, tmp_path / "new")

    assert result.exit_code == 0, result.output  # said, not refused
    said = " ".join(result.stderr.split())
    assert _LEFT_OUT in said
    assert "not on hold here" in said
    assert _WARNING not in said
    assert _LEFT_OUT not in result.stdout
    [notice] = restore_backup(archive, home=tmp_path / "api").notices
    assert _LEFT_OUT in notice
    assert str(legacy) in notice
    assert str(tmp_path / "api" / "registries") in notice


def test_a_hold_location_that_could_not_be_read_is_named_too(
    home: Path, tmp_path: Path
) -> None:
    link = tmp_path / ".novafabric" / "registries"
    link.parent.mkdir()
    link.symlink_to(tmp_path / "unmounted")
    archive = create_backup(tmp_path / "set.tar.gz", home=home).archive_path

    [notice] = restore_backup(archive, home=tmp_path / "api").notices
    assert "could not be looked for" in notice
    assert str(link) in notice


def test_a_set_of_an_early_release_gets_one_warning_not_two(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _legacy_hold(tmp_path)
    monkeypatch.setattr(create_mod, "collect_extended_components", _old_collector)
    archive = create_backup(tmp_path / "old.tar.gz", home=home).archive_path

    [notice] = restore_backup(archive, home=tmp_path / "api").notices
    assert _WARNING in notice
