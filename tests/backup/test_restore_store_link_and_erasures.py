"""``restore --force`` keeps what was decided since the set was taken.

A legal hold written beside a linked capsule store stays in force when the link is
replaced, and a destination behind a broken link refuses the restore before anything
moves.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from novafabric.backup import create_backup, restore_backup
from novafabric.backup.restore import RestoreError
from novafabric.pii.dek import DEKStore
from novafabric.pii.dek.store import ErasureHeldReceipt, ErasureReceipt
from novafabric.registry.store import get_connection, init_schema
from novafabric.retention.holds import active_hold_ids, release_hold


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
    deks = DEKStore(home / "dek.db")
    deks.get_or_create_dek("subj")
    deks.close()
    return home


def _capsule(store: Path, run_id: str, *, old: bool = False) -> Path:
    capsule = store / run_id
    capsule.mkdir(parents=True, exist_ok=True)
    age = timedelta(days=400 if old else 0)
    manifest = {
        "run_id": run_id,
        "created_at": (datetime.now(tz=timezone.utc) - age).isoformat(),
        "metadata": {"tags": "trade" if old else "other"},
    }
    (capsule / "capsule.json").write_text(json.dumps(manifest))
    return capsule


def _ledger(root: Path, hold_id: str, *, released_at: str | None = None) -> Path:
    path = root / "reg" / "holds.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {"hold_id": hold_id, "registry": "reg", "released_at": released_at}
    with path.open("a") as handle:
        handle.write(json.dumps(record) + "\n")
    return path


def _link_the_store(home: Path, tmp_path: Path) -> Path:
    """Move ``<home>/capsules`` to other storage behind a link; return that storage."""
    disk = tmp_path / "mnt" / "x"
    disk.mkdir(parents=True)
    (home / "capsules").rename(disk / "capsules")
    (home / "capsules").symlink_to(disk / "capsules")
    return disk


def _erase(home: Path) -> object:
    deks = DEKStore(home / "dek.db")
    try:
        return deks.erase_subject("subj", [], retention_months=0)
    finally:
        deks.close()


def _step(result: object, name: str) -> str:
    return next(s.detail for s in result.steps if s.name == name)  # type: ignore[attr-defined]


# -- legal holds beside a replaced store link --------------------------------


def test_a_hold_beside_a_replaced_store_link_still_refuses_an_erasure(
    home: Path, tmp_path: Path
) -> None:
    _capsule(home / "capsules", "run1")
    archive = create_backup(tmp_path / "set.tar.gz", home=home).archive_path
    disk = _link_the_store(home, tmp_path)
    _ledger(disk / "registries", "hold-beside")
    (disk / "registries" / "reg" / "worm.db").write_bytes(b"")

    result = restore_backup(archive, home=home, force=True)

    assert result.ok, [s for s in result.steps if not s.ok]
    assert not (home / "capsules").is_symlink()
    assert "1 legal hold record(s)" in _step(result, "prepare-home")
    assert "worm.db" in _step(result, "prepare-home")
    assert isinstance(_erase(home), ErasureHeldReceipt)
    # And it can be released, after which the erasure goes through.
    release_hold("hold-beside", actor="test")
    assert isinstance(_erase(home), ErasureReceipt)


def test_a_released_hold_beside_the_old_store_is_not_carried(
    home: Path, tmp_path: Path
) -> None:
    _capsule(home / "capsules", "run1")
    archive = create_backup(tmp_path / "set.tar.gz", home=home).archive_path
    disk = _link_the_store(home, tmp_path)
    _ledger(disk / "registries", "hold-old", released_at="2026-01-01T00:00:00+00:00")

    result = restore_backup(archive, home=home, force=True)

    assert result.ok
    assert not (home / "registries" / "reg").exists()
    assert "legal hold" not in _step(result, "prepare-home")
    assert isinstance(_erase(home), ErasureReceipt)


def test_a_carried_hold_survives_the_ledger_the_set_brings_back(
    home: Path, tmp_path: Path
) -> None:
    _capsule(home / "capsules", "run1")
    ledger = _ledger(home / "registries", "hold-in-set")
    archive = create_backup(tmp_path / "set.tar.gz", home=home).archive_path
    ledger.unlink()  # so the set's ledger is written where the carried line was put
    disk = _link_the_store(home, tmp_path)
    _ledger(disk / "registries", "hold-beside")

    restore_backup(archive, home=home, force=True)

    assert sorted(active_hold_ids("reg")) == ["hold-beside", "hold-in-set"]


def test_holds_that_cannot_be_read_keep_erasure_refused(home: Path, tmp_path: Path) -> None:
    _capsule(home / "capsules", "run1")
    archive = create_backup(tmp_path / "set.tar.gz", home=home).archive_path
    _link_the_store(home, tmp_path)
    (tmp_path / "mnt").rename(tmp_path / "mnt-away")

    result = restore_backup(archive, home=home, force=True)

    assert "could not be read" in _step(result, "prepare-home")
    [hold_id] = active_hold_ids()
    assert hold_id.startswith("hold-unread-")
    assert isinstance(_erase(home), ErasureHeldReceipt)
    release_hold(hold_id, actor="test")
    assert active_hold_ids() == []


def test_a_broken_external_store_link_refuses_before_anything_moves(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = tmp_path / "data" / "capsules"
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(store))
    _capsule(store, "run1")
    archive = create_backup(tmp_path / "set.tar.gz", home=home).archive_path
    link = tmp_path / "linked-capsules"
    link.symlink_to(tmp_path / "away" / "capsules")
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(link))
    before = sorted(p.name for p in home.iterdir())

    with pytest.raises(RestoreError, match="does not resolve.*Nothing was changed"):
        restore_backup(archive, home=home, force=True)

    assert sorted(p.name for p in home.iterdir()) == before
