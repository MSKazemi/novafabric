"""``restore --force`` keeps what was decided since the set was taken.

A legal hold written beside a linked capsule store stays in force when the link is
replaced, a destination behind a broken link refuses the restore before anything
moves, and a capsule that a retention purge erased does not come back.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.backup import create_backup, restore_backup
from novafabric.backup.restore import RestoreError, _not_before, _purged_ids
from novafabric.cli.main import app
from novafabric.pii.dek import DEKStore
from novafabric.pii.dek.store import ErasureHeldReceipt, ErasureReceipt
from novafabric.pii.erasure_audit import audit_erasure
from novafabric.registry.store import get_connection, init_schema
from novafabric.retention.holds import active_hold_ids, release_hold
from novafabric.retention.models import PURGE_RESIDUE_REASON

_POLICY = (
    "registry: prod\nretention_days: 1\nbindings:\n"
    "  - {id: purge-old, match: {tag: trade}, window: P90D, action: purge}\n"
)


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


def _policy(home: Path) -> None:
    (home / "registries" / "prod").mkdir(parents=True, exist_ok=True)
    (home / "registries" / "prod" / "retention-policy.yaml").write_text(_POLICY)


def _nova(*args: str) -> None:
    result = CliRunner().invoke(app, list(args), catch_exceptions=False)
    assert result.exit_code == 0, result.output


def _purge() -> None:
    _nova("retention", "apply", "-r", "prod", "--yes")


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


@pytest.mark.parametrize("away", [False, True])
def test_a_second_forced_restore_keeps_the_hold_and_the_held_key(
    home: Path, tmp_path: Path, away: bool
) -> None:
    _capsule(home / "capsules", "run1")
    archive = create_backup(tmp_path / "set.tar.gz", home=home).archive_path
    receipt = _erase(home)  # each restore brings the key back and replays this erasure
    assert isinstance(receipt, ErasureReceipt)
    audit_erasure("subj", receipt, actor="test", via="nova pii erase")
    disk = _link_the_store(home, tmp_path)
    _ledger(disk / "registries", "hold-beside")
    if away:
        (tmp_path / "mnt").rename(tmp_path / "mnt-away")

    in_force: list[list[str]] = []
    for _ in range(2):
        result = restore_backup(archive, home=home, force=True)
        # The replay reports the held key instead of destroying it.
        assert "crypto-shred-replay" in [s.name for s in result.steps if not s.ok]
        in_force.append(sorted(active_hold_ids()))
        assert isinstance(_erase(home), ErasureHeldReceipt)
        deks = DEKStore(home / "dek.db")
        assert deks.get_dek("subj") is not None
        deks.close()

    first, second = in_force
    assert first == second  # neither lost nor placed twice
    assert first[0].startswith("hold-unread-") if away else first == ["hold-beside"]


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


# -- capsules that a retention purge erased ----------------------------------


def test_a_purged_capsule_stays_erased_after_restoring_an_older_set(
    home: Path, tmp_path: Path
) -> None:
    _policy(home)
    _capsule(home / "capsules", "cap-old", old=True)
    _capsule(home / "capsules", "cap-kept")
    (home / "scores" / "cap-old").mkdir(parents=True)
    (home / "scores" / "cap-old" / "seal.jsonl").write_text("{}\n")
    conn = sqlite3.connect(home / "metadata.db")
    conn.execute("CREATE TABLE runs (run_id TEXT)")
    conn.executemany("INSERT INTO runs VALUES (?)", [("cap-old",), ("cap-kept",)])
    conn.commit()
    conn.close()
    archive = create_backup(tmp_path / "set.tar.gz", home=home).archive_path
    _purge()
    assert not (home / "capsules" / "cap-old").exists()

    first = restore_backup(archive, home=home, force=True)
    # The log that records the purge was moved aside by the first restore.
    second = restore_backup(archive, home=home, force=True)

    for result in (first, second):
        assert result.ok, [s for s in result.steps if not s.ok]
        assert "NOT restored" in _step(result, "extract")
        assert "cap-old" in _step(result, "capsule-erasure-replay")
    assert not (home / "capsules" / "cap-old").exists()
    assert not (home / "scores" / "cap-old").exists()
    assert (home / "capsules" / "cap-kept" / "capsule.json").is_file()
    conn = sqlite3.connect(home / "metadata.db")
    assert conn.execute("SELECT run_id FROM runs").fetchall() == [("cap-kept",)]
    conn.close()


def test_an_ordinary_delete_is_undone_by_a_restore(home: Path, tmp_path: Path) -> None:
    capsule = _capsule(home / "capsules", "cap-old", old=True)
    (capsule / "capsule.yaml").write_text("run_id: cap-old\n")  # what delete looks for
    archive = create_backup(tmp_path / "set.tar.gz", home=home).archive_path
    _nova("capsule", "delete", "cap-old", "--registry", "prod", "--force")

    result = restore_backup(archive, home=home, force=True)

    assert result.ok
    assert (home / "capsules" / "cap-old" / "capsule.json").is_file()
    assert "capsule-erasure-replay" not in [s.name for s in result.steps]


def test_a_capsule_written_again_after_its_purge_is_restored(
    home: Path, tmp_path: Path
) -> None:
    _policy(home)
    _capsule(home / "capsules", "cap-old", old=True)
    _purge()
    _capsule(home / "capsules", "cap-old")  # imported again, then backed up
    archive = create_backup(tmp_path / "set.tar.gz", home=home).archive_path

    result = restore_backup(archive, home=home, force=True)

    assert result.ok
    assert (home / "capsules" / "cap-old" / "capsule.json").is_file()


def test_a_skipped_external_capsule_leaves_the_live_one_in_place(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = tmp_path / "data" / "capsules"
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(store))
    _policy(home)
    _capsule(store, "cap-old", old=True)
    archive = create_backup(tmp_path / "set.tar.gz", home=home).archive_path
    _purge()
    again = _capsule(store, "cap-old") / "capsule.json"
    written = again.read_text()

    result = restore_backup(archive, home=home, force=True)

    assert "NOT restored" in _step(result, "extract")
    assert again.read_text() == written


def test_which_purge_records_keep_a_capsule_out(tmp_path: Path) -> None:
    since = "2026-06-01T00:00:00+00:00"
    base = {"action": "purge", "swept_at": "2026-06-02T00:00:00Z"}
    records = {
        "applied": {"outcome": "applied"},
        "residue": {"outcome": "error", "reason": f"{PURGE_RESIDUE_REASON} at /x"},
        "no-time": {"outcome": "applied", "swept_at": None},
        "older": {"outcome": "applied", "swept_at": "2026-05-31T23:59:59Z"},
        "failed": {"outcome": "error", "reason": "backend_error: disk"},
        "held": {"outcome": "skipped"},
        "shredded": {"outcome": "applied", "action": "crypto-shred"},
    }
    log = tmp_path / "audit.jsonl"
    log.write_text(
        "".join(
            json.dumps(
                {"event_type": "retention.action", "details": base | extra | {"item_id": i}}
            )
            + "\n"
            for i, extra in records.items()
        )
    )

    assert _purged_ids(log, since) == {"applied", "residue", "no-time"}
    assert _not_before("2026-05-01T00:00:00", since)  # no offset: cannot compare
