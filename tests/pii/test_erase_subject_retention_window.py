"""``DEKStore.erase_subject`` follows ``NOVA_AI_ACT_RETENTION_MONTHS`` when no window is given."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from novafabric.pii.dek.store import DEKStore, ErasureDeferredReceipt, ErasureReceipt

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
