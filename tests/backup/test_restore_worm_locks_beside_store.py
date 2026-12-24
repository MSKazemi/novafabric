"""``restore --force`` never leaves a WORM lock behind a store link it replaces.

A ``worm.db`` beside the old link target is read by nothing once the link is gone, so
a lock in force there refuses the restore before anything changes, until the restored
home has the same lock.
"""

from __future__ import annotations

import re
import shutil
import sqlite3
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.backup import create_backup, restore_backup
from novafabric.backup.coverage import HOME_CAPSULE_TREES
from novafabric.backup.restore import RestoreError
from novafabric.cli.main import app
from novafabric.registry.store import get_connection, init_schema
from novafabric.retention.holds import active_hold_ids
from novafabric.retention.worm_state import read_worm_locks
from novafabric.storage._local_worm import HELD_INDEFINITELY, LocalWormAdapter

_DOC = Path(__file__).parents[2] / "docs" / "ops" / "backup-restore.md"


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


def _set_and_link(home: Path, tmp_path: Path, tree: str) -> tuple[Path, Path]:
    """Back up a home with one capsule, then move its *tree* behind a link.

    Returns the set and the path of the ``worm.db`` beside the link target.
    """
    capsule = home / tree / "run1"
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text("run_id: run1\n")
    (capsule / "capsule.json").write_text('{"run_id": "run1"}')
    archive = create_backup(tmp_path / "set.tar.gz", home=home).archive_path
    disk = tmp_path / "mnt"
    disk.mkdir()
    (home / tree).rename(disk / tree)
    (home / tree).symlink_to(disk / tree)
    worm = disk / "registries" / "reg" / "worm.db"
    worm.parent.mkdir(parents=True)
    return archive, worm


def _lock(db: Path, *, days: int, hold: str | None = None, run_id: str = "run1") -> None:
    db.parent.mkdir(parents=True, exist_ok=True)
    adapter = LocalWormAdapter(db)
    adapter.put(run_id, b"x", days)
    if hold is not None:
        adapter.lock(run_id, hold)


def _snapshot(root: Path) -> dict[str, tuple[int, bytes | str]]:
    """Every entry under *root*: its modification time, and its content or link target."""
    return {
        str(path.relative_to(root)): (
            path.lstat().st_mtime_ns,
            str(path.readlink())
            if path.is_symlink()
            else (b"" if path.is_dir() else path.read_bytes()),
        )
        for path in [root, *root.rglob("*")]
    }


def _refused(archive: Path, home: Path, *named: Path) -> None:
    before = _snapshot(home)
    with pytest.raises(RestoreError, match="Nothing was changed") as refusal:
        restore_backup(archive, home=home, force=True)
    for path in named:
        assert str(path) in str(refusal.value)
    assert _snapshot(home) == before


def _delete(store: Path) -> int:
    args = ["capsule", "delete", "run1", "-r", "reg", "--force", "--capsule-dir", str(store)]
    return CliRunner().invoke(app, args, catch_exceptions=False).exit_code


@pytest.mark.parametrize("tree", HOME_CAPSULE_TREES)
def test_an_unexpired_lock_refuses_until_the_home_has_it(
    home: Path, tmp_path: Path, tree: str
) -> None:
    archive, worm = _set_and_link(home, tmp_path, tree)
    _lock(worm, days=30)

    _refused(archive, home, worm)

    # The way forward: the lock is copied, the old file stays where it is.
    kept = home / "registries" / "reg" / "worm.db"
    kept.parent.mkdir(parents=True)
    shutil.copy2(worm, kept)
    result = restore_backup(archive, home=home, force=True)

    assert result.ok, [s for s in result.steps if not s.ok]
    assert not (home / tree).is_symlink()
    assert _delete(home / tree) != 0
    assert (home / tree / "run1" / "capsule.yaml").is_file()


@pytest.mark.parametrize("tree", HOME_CAPSULE_TREES)
def test_a_legal_hold_in_an_expired_row_refuses(home: Path, tmp_path: Path, tree: str) -> None:
    archive, worm = _set_and_link(home, tmp_path, tree)
    _lock(worm, days=-1, hold="case-7")

    _refused(archive, home, worm)


@pytest.mark.parametrize("tree", HOME_CAPSULE_TREES)
def test_an_expired_lock_does_not_stop_the_restore(
    home: Path, tmp_path: Path, tree: str
) -> None:
    archive, worm = _set_and_link(home, tmp_path, tree)
    _lock(worm, days=-1)

    result = restore_backup(archive, home=home, force=True)

    assert result.ok, [s for s in result.steps if not s.ok]
    assert not (home / tree).is_symlink()
    assert _delete(home / tree) == 0


@pytest.mark.parametrize("tree", HOME_CAPSULE_TREES)
def test_without_a_worm_db_the_restore_proceeds(home: Path, tmp_path: Path, tree: str) -> None:
    archive, _ = _set_and_link(home, tmp_path, tree)

    result = restore_backup(archive, home=home, force=True)

    assert result.ok, [s for s in result.steps if not s.ok]
    assert not (home / tree).is_symlink()


def _empty(worm: Path) -> None:
    worm.write_bytes(b"")


def _not_sqlite(worm: Path) -> None:
    worm.write_bytes(b"not a database, but long enough to be read as one" * 4)


def _dangling(worm: Path) -> None:
    worm.symlink_to(worm.parent / "away.db")


@pytest.mark.parametrize("damage", [_empty, _not_sqlite, _dangling])
@pytest.mark.parametrize("tree", HOME_CAPSULE_TREES)
def test_a_worm_db_that_cannot_be_read_refuses(
    home: Path, tmp_path: Path, tree: str, damage: Callable[[Path], None]
) -> None:
    archive, worm = _set_and_link(home, tmp_path, tree)
    damage(worm)

    _refused(archive, home, worm)


def test_a_shorter_lock_in_the_home_does_not_cover_the_old_one(
    home: Path, tmp_path: Path
) -> None:
    archive, worm = _set_and_link(home, tmp_path, "capsules")
    _lock(worm, days=30)
    kept = home / "registries" / "reg" / "worm.db"
    _lock(kept, days=5)

    _refused(archive, home, worm, kept)


def test_a_lock_under_another_registry_does_not_cover_the_old_one(
    home: Path, tmp_path: Path
) -> None:
    archive, worm = _set_and_link(home, tmp_path, "capsules")
    _lock(worm, days=30)
    _lock(home / "registries" / "other" / "worm.db", days=60)

    _refused(archive, home, worm)


def test_a_refusal_for_a_lock_copies_no_hold_either(home: Path, tmp_path: Path) -> None:
    archive, worm = _set_and_link(home, tmp_path, "capsules")
    _lock(worm, days=30)
    (worm.parent / "holds.jsonl").write_text(
        '{"hold_id": "hold-beside", "registry": "reg", "released_at": null}\n'
    )

    _refused(archive, home, worm)

    assert active_hold_ids() == []


def test_the_documented_merge_keeps_every_lock(home: Path, tmp_path: Path) -> None:
    """The SQL in the runbook: latest date, every hold id, and the restore accepts it."""
    archive, worm = _set_and_link(home, tmp_path, "capsules")
    kept = home / "registries" / "reg" / "worm.db"
    _lock(worm, days=30, run_id="longer-there")
    _lock(kept, days=5, run_id="longer-there")
    _lock(worm, days=5, run_id="longer-here")
    _lock(kept, days=30, run_id="longer-here")
    _lock(worm, days=1, hold="case-7", run_id="held-twice")
    _lock(kept, days=1, hold="case-8", run_id="held-twice")
    _lock(worm, days=30, run_id="only-there")
    _lock(kept, days=30, run_id="only-here")
    _refused(archive, home, worm, kept)
    [sql] = re.findall(
        r"(ATTACH '/old/registries/<r>/worm\.db' AS old;.*?)\n *SQL\n", _DOC.read_text(), re.S
    )

    conn = sqlite3.connect(kept)
    conn.executescript(sql.replace("/old/registries/<r>/worm.db", str(worm)))
    rows = dict(conn.execute("SELECT capsule_id, hold_ids FROM worm_capsules"))
    conn.close()

    assert rows == {
        "longer-there": "",
        "longer-here": "",
        "held-twice": "case-8,case-7",
        "only-there": "",
        "only-here": "",
    }
    locks = read_worm_locks([kept])
    assert locks.pop("held-twice") == HELD_INDEFINITELY
    assert min(locks.values()) > datetime.now(tz=timezone.utc) + timedelta(days=29)
    assert restore_backup(archive, home=home, force=True).ok
