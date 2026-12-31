"""Lineage reads on Postgres and AGE run under a bounded statement_timeout.

A recording fake replaces ``psycopg.connect``, so these are unit tests: they
prove the bound reaches the connection inside each read's transaction, that the
environment and the constructor argument set it, that writes stay unbounded,
and that a cancelled query surfaces as ``LineageQueryTimeoutError`` without the
SQL or the driver error. The real-Postgres proof is
``test_postgres_backend.py::test_statement_timeout_cancels_a_slow_read``.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

import pytest

from novafabric._pg_statement_timeout import ENV_VAR, StatementTimeoutError
from novafabric.lineage._types import LineageEdge
from novafabric.lineage.backends.age import AGELineageStore
from novafabric.lineage.backends.postgres import (
    LineageQueryTimeoutError,
    PostgresLineageStore,
)

psycopg = pytest.importorskip("psycopg")

_SQL_MARKER = "WITH RECURSIVE"


@dataclass(frozen=True)
class Executed:
    sql: str
    in_transaction: bool


class _Cursor:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def fetchall(self) -> list[Any]:
        return list(self._rows)

    def fetchone(self) -> Any:
        return self._rows[0] if self._rows else None


class FakeConn:
    """Answers the few reads the backends make; can raise on a chosen statement."""

    def __init__(self) -> None:
        self.statements: list[Executed] = []
        self.connect_kwargs: dict[str, Any] = {}
        self.depth = 0
        self.raise_on: tuple[str, BaseException] | None = None
        self.session_timeout = "0"

    def execute(self, query: Any, params: Any = None) -> _Cursor:
        text = str(query)
        self.statements.append(Executed(text, self.depth > 0))
        if self.raise_on is not None and self.raise_on[0] in text:
            raise self.raise_on[1]
        if "pg_settings" in text:
            return _Cursor([(self.session_timeout,)])
        if "FROM lineage_nodes WHERE ref" in text:
            return _Cursor([("node-1",)])
        if "ag_catalog.ag_graph" in text:
            return _Cursor([(1,)])
        return _Cursor([])

    @contextmanager
    def transaction(self) -> Iterator[None]:
        self.depth += 1
        try:
            yield
        finally:
            self.depth -= 1

    def close(self) -> None:
        pass


@pytest.fixture
def conn(monkeypatch: pytest.MonkeyPatch) -> FakeConn:
    fake = FakeConn()

    def fake_connect(*args: Any, **kwargs: Any) -> FakeConn:
        fake.connect_kwargs = kwargs
        return fake

    monkeypatch.setattr(psycopg, "connect", fake_connect)
    monkeypatch.delenv(ENV_VAR, raising=False)
    return fake


def _set_local(conn: FakeConn) -> list[Executed]:
    return [s for s in conn.statements if s.sql.startswith("SET LOCAL statement_timeout")]


def _edge() -> LineageEdge:
    return LineageEdge(
        edge_type="consumed",
        source={"kind": "run", "run_id": "01RUNA"},
        target={"kind": "asset", "asset_ref": "a@1", "registry": "local"},
        confidence="high",
        capsule_run_id="01RUNA",
    )


# ── Postgres backend ─────────────────────────────────────────────────────────


def test_traversal_runs_under_the_default_bound(conn: FakeConn) -> None:
    store = PostgresLineageStore("postgresql://u@h/db")
    assert store.statement_timeout_ms == 30_000
    conn.statements.clear()

    store.provenance("01RUNA", 3)

    sets = _set_local(conn)
    # One per read: the start-node lookup and the recursive CTE.
    assert [s.sql for s in sets] == ["SET LOCAL statement_timeout = 30000"] * 2
    assert all(s.in_transaction for s in conn.statements)
    cte = next(i for i, s in enumerate(conn.statements) if _SQL_MARKER in s.sql)
    assert conn.statements[cte - 1].sql == "SET LOCAL statement_timeout = 30000"


@pytest.mark.parametrize("method", ["provenance", "blast_radius"])
def test_both_traversal_directions_are_bounded(conn: FakeConn, method: str) -> None:
    store = PostgresLineageStore("postgresql://u@h/db")
    conn.statements.clear()
    getattr(store, method)("01RUNA", 2)
    assert len(_set_local(conn)) == 2


def test_replay_chain_is_bounded(conn: FakeConn) -> None:
    store = PostgresLineageStore("postgresql://u@h/db")
    conn.statements.clear()
    store.replay_chain("01RUNA")
    assert len(_set_local(conn)) == 2


def test_connection_carries_no_session_options(conn: FakeConn) -> None:
    PostgresLineageStore("postgresql://u@h/db")
    assert "options" not in conn.connect_kwargs


def test_env_override_reaches_the_connection(
    conn: FakeConn, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(ENV_VAR, "1500")
    store = PostgresLineageStore("postgresql://u@h/db")
    conn.statements.clear()
    store.provenance("01RUNA", 1)
    assert {s.sql for s in _set_local(conn)} == {"SET LOCAL statement_timeout = 1500"}


def test_constructor_argument_wins_over_env(
    conn: FakeConn, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(ENV_VAR, "1500")
    store = PostgresLineageStore("postgresql://u@h/db", statement_timeout_ms=250)
    conn.statements.clear()
    store.provenance("01RUNA", 1)
    assert {s.sql for s in _set_local(conn)} == {"SET LOCAL statement_timeout = 250"}


def test_zero_disables_the_bound(conn: FakeConn) -> None:
    store = PostgresLineageStore("postgresql://u@h/db", statement_timeout_ms=0)
    conn.statements.clear()
    store.provenance("01RUNA", 1)
    assert _set_local(conn) == []
    assert not any("pg_settings" in s.sql for s in conn.statements)


def test_tighter_operator_value_is_kept(conn: FakeConn) -> None:
    conn.session_timeout = "2000"
    store = PostgresLineageStore("postgresql://u@h/db")
    conn.statements.clear()
    store.provenance("01RUNA", 1)
    assert _set_local(conn) == []


def test_bad_explicit_value_fails_before_connecting(monkeypatch: pytest.MonkeyPatch) -> None:
    def must_not_connect(*_: Any, **__: Any) -> None:
        raise AssertionError("connected before validating statement_timeout_ms")

    monkeypatch.setattr(psycopg, "connect", must_not_connect)
    with pytest.raises(ValueError, match="statement_timeout_ms"):
        PostgresLineageStore("postgresql://u@h/db", statement_timeout_ms=-5)


def test_timeout_raises_the_named_error_without_sql(conn: FakeConn) -> None:
    store = PostgresLineageStore("postgresql://u@h/db", statement_timeout_ms=700)
    conn.raise_on = (
        _SQL_MARKER,
        psycopg.errors.QueryCanceled("canceling statement due to statement timeout"),
    )

    with pytest.raises(LineageQueryTimeoutError) as info:
        store.provenance("01RUNA", 5)

    err = info.value
    assert isinstance(err, StatementTimeoutError)
    assert err.timeout_ms == 700
    assert "700 ms" in str(err) and ENV_VAR in str(err)
    # Never the SQL, never the driver error (also not chained into a traceback).
    assert _SQL_MARKER not in str(err) and "lineage_edges" not in str(err)
    assert "canceling statement" not in str(err)
    assert err.__cause__ is None and err.__suppress_context__ is True


def test_other_database_errors_propagate_unchanged(conn: FakeConn) -> None:
    store = PostgresLineageStore("postgresql://u@h/db")
    boom = psycopg.errors.UndefinedTable("relation lineage_edges does not exist")
    conn.raise_on = (_SQL_MARKER, boom)
    with pytest.raises(psycopg.errors.UndefinedTable) as info:
        store.provenance("01RUNA", 5)
    assert info.value is boom


def test_insert_is_not_bounded(conn: FakeConn) -> None:
    store = PostgresLineageStore("postgresql://u@h/db")
    conn.statements.clear()
    store.insert(_edge())
    assert any("INSERT INTO lineage_edges" in s.sql for s in conn.statements)
    assert _set_local(conn) == []


# ── AGE backend ──────────────────────────────────────────────────────────────


def test_age_traversal_is_bounded(conn: FakeConn) -> None:
    store = AGELineageStore("postgresql://u@h/db")
    conn.statements.clear()
    store.provenance("01RUNA", 3)
    cypher = next(i for i, s in enumerate(conn.statements) if "cypher(" in s.sql)
    assert conn.statements[cypher - 1].sql == "SET LOCAL statement_timeout = 30000"
    assert conn.statements[cypher].in_transaction


def test_age_env_override(conn: FakeConn, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ENV_VAR, "900")
    store = AGELineageStore("postgresql://u@h/db")
    conn.statements.clear()
    store.blast_radius("01RUNA", 2)
    assert {s.sql for s in _set_local(conn)} == {"SET LOCAL statement_timeout = 900"}


def test_age_timeout_raises_the_named_error(conn: FakeConn) -> None:
    store = AGELineageStore("postgresql://u@h/db")
    conn.raise_on = ("cypher(", psycopg.errors.QueryCanceled("canceling statement"))
    with pytest.raises(LineageQueryTimeoutError) as info:
        store.provenance("01RUNA", 10)
    assert "cypher" not in str(info.value).lower()
    assert info.value.__cause__ is None


def test_age_insert_is_not_bounded(conn: FakeConn) -> None:
    store = AGELineageStore("postgresql://u@h/db")
    conn.statements.clear()
    store.insert(_edge())
    assert any("MERGE" in s.sql for s in conn.statements)
    assert _set_local(conn) == []


def test_age_insert_takes_the_writer_lock_in_one_transaction(
    conn: FakeConn, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = AGELineageStore("postgresql://u@h/db")
    conn.statements.clear()
    opened = 0
    transaction = conn.transaction

    def counting() -> Any:
        nonlocal opened
        opened += 1
        return transaction()

    monkeypatch.setattr(conn, "transaction", counting)

    store.insert(_edge())

    assert conn.isolation_level is psycopg.IsolationLevel.READ_COMMITTED  # type: ignore[attr-defined]
    writes = [s for s in conn.statements if "advisory" in s.sql or "cypher(" in s.sql]
    assert "pg_advisory_xact_lock" in writes[0].sql
    assert len(writes) == 4  # the lock, two nodes, one edge
    assert opened == 1
    assert all(s.in_transaction for s in writes)

