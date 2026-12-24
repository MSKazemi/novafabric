"""Erasure receipts, the erasure queue and import receipts travel in a backup set;
restore only adds them. What stays out of a set is named in its coverage."""

from __future__ import annotations

import shutil
import sqlite3
import sys
import tarfile
from pathlib import Path

import pytest

from novafabric.audit import AuditEventType, AuditLog
from novafabric.backup import create_backup, restore_backup
from novafabric.backup.create import BackupCreateError
from novafabric.pii.erasure_queue import ErasureQueue
from novafabric.registry.store import get_connection, init_schema


@pytest.fixture()
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr("novafabric.backup.create.load_signing_profile", lambda: None)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit" / "audit.jsonl"))
    conn = get_connection(home / "registry.db")
    init_schema(conn)
    conn.close()
    return home


def _seed(home: Path) -> None:
    receipts = home / "evidence" / "erasure"
    receipts.mkdir(parents=True)
    (receipts / "run-1.receipt.json").write_text(
        '{"subject_id": "subject-1", "erased_at": "2026-07-25T00:00:00+00:00"}'
    )
    imports = home / "import-receipts"
    imports.mkdir()
    (imports / "i1.json").write_text('{"import_id": "i1"}')
    ErasureQueue(home / "erasure.db").close()  # a restore refuses a queue it cannot read
    conn = sqlite3.connect(home / "erasure.db")
    conn.execute("CREATE TABLE t (x TEXT)")
    conn.execute("INSERT INTO t VALUES ('at-backup')")
    conn.commit()
    conn.close()


def _queue(home: Path) -> list[str]:
    conn = sqlite3.connect(home / "erasure.db")
    try:
        return [r[0] for r in conn.execute("SELECT x FROM t ORDER BY rowid")]
    finally:
        conn.close()


def _deks(db: Path, *subjects: str) -> None:
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE data_subject_deks "
        "(subject_id TEXT PRIMARY KEY, dek_hex TEXT, created_at TEXT)"
    )
    conn.executemany(
        "INSERT INTO data_subject_deks VALUES (?, '00', '2026-07-24T00:00:00+00:00')",
        [(s,) for s in subjects],
    )
    conn.commit()
    conn.close()


def test_fresh_machine_restore_replays_a_shred_from_the_restored_receipt(
    home: Path, tmp_path: Path
) -> None:
    _seed(home)
    _deks(home / "dek.db", "subject-1", "subject-2")
    AuditLog(tmp_path / "audit" / "audit.jsonl").append(
        event_type=AuditEventType.RETENTION_ACTION,
        actor="retention-sweep",
        resource_id="run-1",
        details={
            "action": "crypto-shred",
            "outcome": "applied",
            "item_id": "run-1",
            "erasure_receipt_ref": str(home / "evidence" / "erasure" / "run-1.receipt.json"),
        },
    )
    archive = create_backup(tmp_path / "set.tar.gz", home=home).archive_path
    shutil.rmtree(home)  # the old machine is gone, and its paths with it
    target = tmp_path / "new-machine"

    result = restore_backup(archive, home=target, audit_log_path=tmp_path / "b" / "audit.jsonl")

    assert result.ok, [s for s in result.steps if not s.ok]
    conn = sqlite3.connect(target / "dek.db")
    left = [r[0] for r in conn.execute("SELECT subject_id FROM data_subject_deks")]
    conn.close()
    assert left == ["subject-2"]
    assert (target / "import-receipts" / "i1.json").is_file()
    assert _queue(target) == ["at-backup"]
    receipt = target / "evidence" / "erasure" / "run-1.receipt.json"
    assert receipt.stat().st_mode & 0o777 == 0o600


def test_force_restore_never_rolls_back_live_erasure_state(home: Path, tmp_path: Path) -> None:
    _seed(home)
    archive = create_backup(tmp_path / "set.tar.gz", home=home).archive_path
    receipts = home / "evidence" / "erasure"
    (receipts / "run-1.receipt.json").write_text('{"subject_id": "live"}')
    (receipts / "run-2.receipt.json").write_text('{"subject_id": "newer"}')
    (home / "evidence" / "other.txt").write_text("not in any set")
    (home / "import-receipts" / "i1.json").unlink()
    conn = sqlite3.connect(home / "erasure.db")
    conn.execute("INSERT INTO t VALUES ('after-backup')")
    conn.commit()
    conn.close()

    result = restore_backup(archive, home=home, force=True)

    assert (receipts / "run-1.receipt.json").read_text() == '{"subject_id": "live"}'
    assert (receipts / "run-2.receipt.json").is_file()
    assert (home / "evidence" / "other.txt").is_file()
    assert (home / "import-receipts" / "i1.json").is_file()  # missing: added back
    assert _queue(home) == ["at-backup", "after-backup"]
    extract = next(s for s in result.steps if s.name == "extract")
    assert "2 live erasure and import record file(s) kept" in extract.detail


def test_tokens_and_legacy_holds_stay_out_and_the_set_says_so(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("tokens.jsonl", ".serve-token", ".server-token"):
        (home / name).write_text("not-a-real-" + "token")
    legacy = tmp_path / "cwd" / ".novafabric" / "registries" / "prod"
    legacy.mkdir(parents=True)
    (legacy / "holds.jsonl").write_text('{"hold_id": "h1"}\n')
    monkeypatch.chdir(tmp_path / "cwd")

    result = create_backup(tmp_path / "set.tar.gz", home=home)

    rows = {c.component: c for c in result.manifest.coverage}
    assert rows["tokens"].status == "excluded"
    assert rows["other-config"].status == "excluded"
    assert rows["legacy-holds"].status == "skipped"
    assert str(legacy.parent) in (rows["legacy-holds"].detail or "")
    with tarfile.open(result.archive_path) as tar:
        names = tar.getnames()
    assert not [n for n in names if "token" in n or "holds" in n]


@pytest.mark.skipif(
    sys.platform == "win32", reason="Windows does not remove a working directory"
)
def test_a_set_is_refused_when_the_legacy_holds_cannot_be_located(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gone = tmp_path / "gone"
    gone.mkdir()
    monkeypatch.chdir(gone)
    gone.rmdir()

    with pytest.raises(BackupCreateError, match="working directory is gone"):
        create_backup(tmp_path / "set.tar.gz", home=home)

    assert not (tmp_path / "set.tar.gz").exists()


def test_a_hold_location_behind_a_broken_link_is_not_absent(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    link = tmp_path / "cwd" / ".novafabric" / "registries"
    link.parent.mkdir(parents=True)
    link.symlink_to(tmp_path / "unmounted")
    monkeypatch.chdir(tmp_path / "cwd")

    result = create_backup(tmp_path / "set.tar.gz", home=home)

    [row] = [c for c in result.manifest.coverage if c.component == "legacy-holds"]
    assert row.status == "skipped"
    assert str(link) in (row.detail or "")


def test_no_legacy_hold_ledgers_reads_as_absent(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    result = create_backup(tmp_path / "set.tar.gz", home=home)

    rows = {c.component: c.status for c in result.manifest.coverage}
    assert rows["legacy-holds"] == "absent"
    assert rows["erasure-receipts"] == rows["erasure-queue"] == "absent"
