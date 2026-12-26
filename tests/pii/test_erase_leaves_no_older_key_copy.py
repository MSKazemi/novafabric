"""An erasure also removes the copies of the key that an earlier change left in free space.

A SQLite session without ``secure_delete`` leaves the old text of a row that it changes. Each
test makes that copy with ``secure_delete`` off, so it is there on every build of SQLite.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.audit import AuditLog
from novafabric.cli import pii_erase
from novafabric.cli.main import app
from novafabric.pii import erasure_queue as eq
from novafabric.pii.dek import (
    DEKStore,
    ErasureHeldReceipt,
    ErasureHold,
    ErasureReceipt,
    KeyCopiesRemainError,
    open_dek_store,
)
from novafabric.pii.dek import store as store_module
from novafabric.retention.actions import SweepExecutor
from novafabric.retention.models import RetentionBinding, SweepItem
from novafabric.retention.sweep import HoldContext, plan_sweep

TABLE = "data_subject_deks"
SUBJECTS = ["subj-0", "subj-1", "subj-2", "subj-3"]
ERASED = "subj-1"


@pytest.fixture()
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.setenv("NOVA_PII_PEPPER", "older-copy-pepper")
    return home


def _change_the_row(conn: sqlite3.Connection) -> None:
    conn.execute(
        f"UPDATE {TABLE} SET tenant_id = 'a-longer-tenant-name' WHERE subject_id = ?", (ERASED,)
    )


def _rebuild_the_table(conn: sqlite3.Connection) -> None:
    [ddl] = conn.execute("SELECT sql FROM sqlite_master WHERE name = ?", (TABLE,)).fetchone()
    conn.execute(f"CREATE TABLE copied AS SELECT * FROM {TABLE}")
    conn.execute(f"DROP TABLE {TABLE}")
    conn.execute(ddl)
    conn.execute(f"INSERT INTO {TABLE} SELECT * FROM copied")
    conn.execute("DROP TABLE copied")


CHANGES = [_change_the_row, _rebuild_the_table]


def _copies(home: Path, key: str) -> int:
    return sum(p.read_bytes().count(key.encode()) for p in home.glob("dek.db*"))


def _store_with_an_old_copy(
    home: Path, change: Callable[[sqlite3.Connection], None] = _rebuild_the_table
) -> dict[str, str]:
    """The keys by subject; the file holds the one of ``ERASED`` more than once."""
    store = DEKStore(home / "dek.db")
    keys = {s: store.get_or_create_dek(s).dek_hex for s in SUBJECTS}
    store.close()
    conn = sqlite3.connect(home / "dek.db")
    conn.execute("PRAGMA secure_delete=OFF")
    change(conn)
    conn.commit()
    conn.close()
    copies = _copies(home, keys[ERASED])
    assert copies > 1, "the store has no older copy, so the test would show nothing"
    return keys


def _erase(*more: str) -> tuple[int, str, str]:
    result = CliRunner().invoke(app, ["pii", "erase", ERASED, "--retention-months", "0", *more])
    return result.exit_code, result.stdout, result.stderr


def _open_impatient(home: Path) -> DEKStore:
    store = open_dek_store(home)
    store._conn.execute("PRAGMA busy_timeout=50")  # 30 s otherwise
    return store


@pytest.mark.parametrize("change", CHANGES)
def test_the_erasure_leaves_no_older_copy(
    home: Path, change: Callable[[sqlite3.Connection], None], caplog: pytest.LogCaptureFixture
) -> None:
    keys = _store_with_an_old_copy(home, change)

    with caplog.at_level(logging.DEBUG):
        code, out, err = _erase()

    assert code == 0 and "DEK destroyed" in err
    left = _copies(home, keys[ERASED])  # a number: a failing assert must not print a key
    assert left == 0
    shown = keys[ERASED] in out + err + "".join(str(vars(r)) for r in caplog.records)
    assert not shown
    store = DEKStore(home / "dek.db")
    kept = {r.subject_id for r in store.list_subjects()}
    same = all(store.get_or_create_dek(s).dek_hex == keys[s] for s in kept)
    store.close()
    assert kept == set(SUBJECTS) - {ERASED} and same


def test_an_idle_second_connection_does_not_keep_the_copy(home: Path) -> None:
    keys = _store_with_an_old_copy(home)
    other = DEKStore(home / "dek.db")
    assert len(other.list_subjects()) == len(SUBJECTS)

    code, _, _ = _erase()

    left = _copies(home, keys[ERASED])
    other.close()
    assert (code, left) == (0, 0)


def test_a_store_that_cannot_be_cleared_keeps_the_key_and_says_so(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Never "destroyed" while a copy can be read; and the erasure can be repeated."""
    keys = _store_with_an_old_copy(home)
    monkeypatch.setattr(pii_erase, "open_dek_store", _open_impatient)
    reader = sqlite3.connect(home / "dek.db")
    reader.execute("BEGIN")
    reader.execute(f"SELECT count(*) FROM {TABLE}").fetchone()  # the file stays as it is

    code, out, err = _erase()

    assert code == 1 and out == ""
    assert "DEK destroyed" not in err
    assert "The key was kept" in err and "another program is reading it" in err
    shown = keys[ERASED] in err
    assert not shown
    store = DEKStore(home / "dek.db")
    row = store.get_dek(ERASED)
    store.close()
    kept = row is not None and row.dek_hex == keys[ERASED]
    assert kept
    assert not (home.parent / "audit.jsonl").exists()  # nothing was erased, so no entry

    reader.close()
    code, out, _ = _erase()
    left = _copies(home, keys[ERASED])
    assert (code, left) == (0, 0)
    assert json.loads(out)["dek_fingerprint"] == store_module.dek_fingerprint(keys[ERASED])


def _through_the_queue(home: Path) -> str:
    queue = eq.ErasureQueue(home / "erasure.db")
    request = queue.create_request(subject_id=ERASED, capsule_ids=["run"])
    state = eq.execute_request(queue, request, home=home, retention_months=0).state
    queue.close()
    return state


def _through_a_sweep(home: Path) -> str:
    created = datetime.now(timezone.utc) - timedelta(days=1)
    item = SweepItem(item_id="run", created_at=created, pii_subject_id=ERASED)
    shred = RetentionBinding.model_validate(
        {"id": "all", "match": {"age": "PT0S"}, "window": "PT0S", "action": "crypto-shred"}
    )
    store = _open_impatient(home)
    [record] = SweepExecutor(
        registry="reg", principal="test", audit_log=AuditLog(home / "audit.jsonl"),
        dek_store=store, retention_months=0, hold_check=lambda _: None,
    ).execute(plan_sweep([item], [shred], HoldContext()), dry_run=False)  # fmt: skip
    store.close()
    return record.outcome.value


@pytest.mark.parametrize(
    ("erase", "refused", "done"),
    [(_through_the_queue, "FAILED", "COMPLETED"), (_through_a_sweep, "error", "applied")],
)
def test_the_queue_and_a_sweep_fail_and_can_be_repeated(
    home: Path, monkeypatch: pytest.MonkeyPatch,
    erase: Callable[[Path], str], refused: str, done: str,
) -> None:  # fmt: skip
    keys = _store_with_an_old_copy(home)
    monkeypatch.setattr(eq, "open_dek_store", _open_impatient)
    reader = sqlite3.connect(home / "dek.db")
    reader.execute("BEGIN")
    reader.execute(f"SELECT count(*) FROM {TABLE}").fetchone()
    assert erase(home) == refused
    reader.close()
    assert erase(home) == done
    left = _copies(home, keys[ERASED])
    assert left == 0


def test_a_store_that_is_being_written_keeps_the_key(home: Path) -> None:
    keys = _store_with_an_old_copy(home)
    writer = sqlite3.connect(home / "dek.db")
    writer.execute("BEGIN IMMEDIATE")
    store = _open_impatient(home)
    with pytest.raises(KeyCopiesRemainError, match="locked"):
        store.erase_subject(ERASED, [], 0)
    writer.close()
    assert isinstance(store.erase_subject(ERASED, [], 0), ErasureReceipt)
    store.close()
    left = _copies(home, keys[ERASED])
    assert left == 0


def test_a_hold_placed_while_the_store_is_cleared_wins(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Clearing the store can wait for another program for many seconds."""
    _store_with_an_old_copy(home)
    holds: list[ErasureHold] = []
    clear = store_module.drop_old_key_copies

    def clear_slowly(conn: sqlite3.Connection) -> None:
        clear(conn)
        holds.append(ErasureHold(hold_id="late-hold", registry="r"))

    monkeypatch.setattr(store_module, "drop_old_key_copies", clear_slowly)
    monkeypatch.setattr(store_module, "active_erasure_holds", lambda _roots, **_: list(holds))
    store = DEKStore(home / "dek.db")
    result = store.erase_subject(ERASED, ["run"], 0)
    kept = store.get_dek(ERASED) is not None
    store.close()
    assert isinstance(result, ErasureHeldReceipt)
    assert [h.hold_id for h in result.holds] == ["late-hold"]
    assert kept


def test_a_restore_that_destroys_a_key_again_leaves_no_older_copy(home: Path) -> None:
    """A backup copies the whole file, with its free space."""
    from novafabric.backup.restore import _force_shred_dek

    keys = _store_with_an_old_copy(home)
    _force_shred_dek(home / "dek.db", ERASED)
    left = _copies(home, keys[ERASED])
    others = all(_copies(home, keys[s]) == 1 for s in SUBJECTS if s != ERASED)
    assert left == 0 and others
