"""An expiry or window end that cannot be read plainly must not pass."""

from __future__ import annotations

import sqlite3

import pytest


def test_uncheckable_mandate_expiry_is_not_reconciled() -> None:
    from novafabric.settlement.facet import AuthorizedTerms, ObservedSettlement, reconcile

    seen = ObservedSettlement(payee="a", observed_at="2026-07-19T00:00:00+00:00")
    naive = reconcile(AuthorizedTerms(payee="a", expiry="2026-07-20T00:00:00"), seen)
    assert not naive.reconciled and "expiry" not in naive.compared
    assert reconcile(
        AuthorizedTerms(payee="a", expiry="2026-07-20T00:00:00Z"), seen
    ).reconciled


def test_pending_move_expiry_is_an_instant(monkeypatch: pytest.MonkeyPatch) -> None:
    from novafabric.registry import protected_labels as pl

    monkeypatch.setattr(pl, "_now", lambda: "2026-01-01T12:00:00+00:00")
    conn = sqlite3.connect(":memory:")
    conn.execute(
        "CREATE TABLE asset_label_pending_moves (asset_name, label, state, expires_at)"
    )
    for expires_at, state in (
        ("2026-01-01T13:00:00+02:00", "expired"),
        ("2026-01-01T11:00:00-02:00", "pending"),
        ("2026-01-01T13:00:00", "expired"),
        ("never", "expired"),
    ):
        conn.execute("DELETE FROM asset_label_pending_moves")
        conn.execute(
            "INSERT INTO asset_label_pending_moves VALUES ('a','l','pending',?)", (expires_at,)
        )
        pl._expire_stale_moves(conn, "a", "l")
        row = conn.execute("SELECT state FROM asset_label_pending_moves").fetchone()
        assert row[0] == state, expires_at
    with pytest.raises(ValueError, match="UTC offset"):
        pl.propose_move("a", "production", "2", expires_at="2026-01-01T13:00:00")


def test_analytics_until_is_an_instant_or_a_whole_day() -> None:
    from novafabric.registry.runs_cache import aggregate_runs_daily, ensure_runs_cache

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    ensure_runs_cache(conn)
    conn.execute(
        "INSERT INTO runs_cache (run_id, created_at) VALUES ('r','2026-01-31T10:00:00+00:00')"
    )
    for until in ("2026-01-31", "2026-01-31T12:00:00+02:00", "2026-01-31T10:00:00Z"):
        assert len(aggregate_runs_daily(conn, until=until)) == 1, until
    for until in ("2026-01-30", "2026-01-31T09:00:00Z", "2026-01-31T11:00:00+02:00"):
        assert aggregate_runs_daily(conn, until=until) == [], until


def test_login_token_with_unplain_expiry_is_not_used(monkeypatch: pytest.MonkeyPatch) -> None:
    from novafabric.cli import login

    def token(expiry: str) -> str | None:
        entry = {"s": {"access_token": "t", "expiry": expiry}}
        monkeypatch.setattr(login, "_load_credentials", lambda: entry)
        return login.get_token("s")

    assert token("2099-01-01T00:00:00+00:00") == "t"
    assert token("2099-01-01T00:00:00") is None
    assert token("garbage") is None
