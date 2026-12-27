"""``DEKStore.erase_subject`` follows ``NOVA_AI_ACT_RETENTION_MONTHS`` when no window is given."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from novafabric.pii.dek import store as store_module
from novafabric.pii.dek.store import (
    DEKStore,
    ErasureDeferredReceipt,
    ErasureReceipt,
    has_unrecorded_erasures,
)

SUBJECT = "s@example.com"
ENV = "NOVA_AI_ACT_RETENTION_MONTHS"


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> DEKStore:
    """A store whose one key is about ten months old."""
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "nf"))
    monkeypatch.delenv(ENV, raising=False)
    deks = DEKStore(tmp_path / "dek.db")
    deks.get_or_create_dek(SUBJECT)
    created = datetime.now(timezone.utc) - timedelta(days=300)
    deks._conn.execute("UPDATE data_subject_deks SET created_at = ?", (created.isoformat(),))
    deks._conn.execute("UPDATE dek_last_used SET last_used_at = ?", (created.isoformat(),))
    deks._conn.commit()
    return deks


def test_the_variable_is_the_window(store: DEKStore, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ENV, "12")
    receipt = store.erase_subject(SUBJECT, [])
    assert isinstance(receipt, ErasureDeferredReceipt)
    assert receipt.retention_months == 12
    assert store.list_subjects()


@pytest.mark.parametrize("value", ["abc", "-1", "1201", "6.5"])
def test_a_variable_that_cannot_be_read_keeps_the_key(
    store: DEKStore, monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv(ENV, value)
    with pytest.raises(ValueError, match=ENV):
        store.erase_subject(SUBJECT, [])
    assert store.list_subjects()


def test_a_negative_window_keeps_the_key(store: DEKStore) -> None:
    with pytest.raises(ValueError, match="retention_months"):
        store.erase_subject(SUBJECT, [], retention_months=-1)
    assert store.list_subjects()


def test_without_the_variable_it_is_six_months(store: DEKStore) -> None:
    assert isinstance(store.erase_subject(SUBJECT, []), ErasureReceipt)
    assert not store.list_subjects()


def test_a_given_window_wins(store: DEKStore, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ENV, "abc")
    assert isinstance(store.erase_subject(SUBJECT, [], retention_months=0), ErasureReceipt)


def _refuse(_receipt: ErasureReceipt) -> None:
    raise RuntimeError("still needed")


def test_a_refusal_right_before_the_end_keeps_the_key(store: DEKStore) -> None:
    key = store.get_dek(SUBJECT)
    with pytest.raises(RuntimeError, match="still needed"):
        store.erase_subject(SUBJECT, [], retention_months=0, before_destroy=_refuse)
    assert key is not None and store.get_dek(SUBJECT) == key


def test_nothing_is_asked_for_a_key_that_is_deferred(store: DEKStore) -> None:
    receipt = store.erase_subject(SUBJECT, [], retention_months=12, before_destroy=_refuse)
    assert isinstance(receipt, ErasureDeferredReceipt)


def test_the_receipt_is_handed_over_while_the_key_still_exists(store: DEKStore) -> None:
    seen: list[ErasureReceipt] = []

    def keep(receipt: ErasureReceipt) -> None:
        # Another connection: this one is in use.
        assert DEKStore(store._db_path).get_dek(SUBJECT) is not None
        seen.append(receipt)

    receipt = store.erase_subject(SUBJECT, ["run-1"], retention_months=0, before_destroy=keep)
    assert seen == [receipt]
    assert receipt.dek_fingerprint and store.get_dek(SUBJECT) is None


def test_what_is_to_be_recorded_is_kept_with_the_receipt(store: DEKStore) -> None:
    db = store._db_path
    assert not has_unrecorded_erasures(db)
    receipt = store.erase_subject(
        SUBJECT, ["run-1"], retention_months=0, before_destroy=lambda _: ("r1", "{}")
    )
    assert store.unrecorded_erasures() == [("r1", receipt.model_dump_json().encode(), b"{}")]
    assert has_unrecorded_erasures(db)
    store.forget_erasure("r1")
    assert store.unrecorded_erasures() == [] and not has_unrecorded_erasures(db)


@pytest.mark.parametrize("captured_again", [True, False])
def test_a_key_erased_during_the_checks_is_not_claimed(
    store: DEKStore, monkeypatch: pytest.MonkeyPatch, captured_again: bool
) -> None:
    """The checks take a while. What is there after them may not be what they were about."""
    clear = store_module.drop_old_key_copies

    def clear_then_lose_the_key(conn: sqlite3.Connection) -> None:
        clear(conn)
        monkeypatch.setattr(store_module, "drop_old_key_copies", clear)
        other = DEKStore(store._db_path)
        other.erase_subject(SUBJECT, [], retention_months=0)
        if captured_again:
            other.get_or_create_dek(SUBJECT)
        other.close()

    monkeypatch.setattr(store_module, "drop_old_key_copies", clear_then_lose_the_key)
    with pytest.raises(KeyError):
        store.erase_subject(
            SUBJECT, [], retention_months=0, before_destroy=lambda _: ("r1", "{}")
        )
    assert store.unrecorded_erasures() == []
    assert (store.get_dek(SUBJECT) is not None) is captured_again


def test_a_store_of_an_older_release_has_nothing_to_record(tmp_path: Path) -> None:
    assert not has_unrecorded_erasures(tmp_path / "none.db")
    assert not (tmp_path / "none.db").exists()
    old = sqlite3.connect(tmp_path / "old.db")
    old.execute("CREATE TABLE data_subject_deks (subject_id TEXT)")
    old.close()
    assert not has_unrecorded_erasures(tmp_path / "old.db")
