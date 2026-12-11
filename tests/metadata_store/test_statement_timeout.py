"""Tenant-context queries on the Postgres metadata store are bounded by a statement_timeout.

The unit tests replace ``psycopg.connect`` with a recording fake, as
``test_tenant_guc_behaviour.py`` does. They prove the ``SET LOCAL
statement_timeout`` lands inside the tenant transaction (pooled and unpooled),
that the environment and the constructor argument set it, that no session-wide
option is used, and that a cancelled statement surfaces as
``MetadataQueryTimeoutError`` with the connection still released. The last test
uses the real container (``postgres_url``) to show Postgres cancelling.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

import psycopg
import pytest

from novafabric._pg_statement_timeout import ENV_VAR, StatementTimeoutError
from novafabric.metadata_store.interface import MetadataQueryTimeoutError
from novafabric.metadata_store.postgres import PostgresMetadataStore

TENANT = UUID("11111111-2222-4333-8444-555555555555")
DSN = "postgresql://u@localhost/db"


@dataclass
class Recorder:
    statements: list[tuple[str, bool]] = field(default_factory=list)
    events: list[str] = field(default_factory=list)
    connect_kwargs: list[dict[str, Any]] = field(default_factory=list)
    session_timeout: Any = "0"


class _Cursor:
    def __init__(self, row: Any) -> None:
        self._row = row

    def fetchone(self) -> Any:
        return self._row

    def fetchall(self) -> list[Any]:
        return [] if self._row is None else [self._row]


class RecordingConnection:
    def __init__(self, rec: Recorder) -> None:
        self._rec = rec
        self._depth = 0
        self.autocommit = False

    def execute(self, query: Any, params: Any = None, **_: Any) -> _Cursor:
        text = str(query)
        self._rec.statements.append((text, self._depth > 0))
        if "pg_settings" in text:
            return _Cursor({"setting": self._rec.session_timeout})
        return _Cursor(None)

    @contextmanager
    def transaction(self) -> Iterator[None]:
        self._depth += 1
        self._rec.events.append("begin")
        try:
            yield
        finally:
            self._depth -= 1
            self._rec.events.append("end")

    def close(self) -> None:
        self._rec.events.append("close")

    def commit(self) -> None:
        self._rec.events.append("commit")

    # psycopg's Connection is a context manager (bootstrap() uses ``with``);
    # leaving the block closes the connection.
    def __enter__(self) -> RecordingConnection:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()


class RecordingPool:
    def __init__(self, rec: Recorder) -> None:
        self._rec = rec

    @contextmanager
    def connection(self) -> Iterator[RecordingConnection]:
        try:
            yield RecordingConnection(self._rec)
        finally:
            self._rec.events.append("returned")

    def close(self) -> None:
        pass


@pytest.fixture
def rec(monkeypatch: pytest.MonkeyPatch) -> Recorder:
    recorder = Recorder()

    def fake_connect(*args: Any, **kwargs: Any) -> RecordingConnection:
        recorder.connect_kwargs.append(kwargs)
        return RecordingConnection(recorder)

    monkeypatch.setattr(psycopg, "connect", fake_connect)
    monkeypatch.delenv(ENV_VAR, raising=False)
    return recorder


def _timeouts(rec: Recorder) -> list[tuple[str, bool]]:
    return [s for s in rec.statements if s[0].startswith("SET LOCAL statement_timeout")]


def _store(rec: Recorder, pooled: bool, **kwargs: Any) -> PostgresMetadataStore:
    return PostgresMetadataStore(DSN, pool=RecordingPool(rec) if pooled else None, **kwargs)


@pytest.mark.parametrize("pooled", [False, True], ids=["connect", "pool"])
def test_tenant_context_sets_the_default_bound_in_the_transaction(
    rec: Recorder, pooled: bool
) -> None:
    store = _store(rec, pooled)
    assert store.statement_timeout_ms == 30_000
    with store.begin_tenant_context(TENANT):
        pass
    assert _timeouts(rec) == [("SET LOCAL statement_timeout = 30000", True)]
    # After the tenant GUC, inside the same transaction.
    texts = [s[0] for s in rec.statements]
    assert texts.index("SET LOCAL statement_timeout = 30000") > next(
        i for i, t in enumerate(texts) if "current_tenant_id" in t
    )
    assert rec.events.count("begin") == 1


def test_no_session_wide_option_on_the_connection(rec: Recorder) -> None:
    store = _store(rec, pooled=False)
    with store.begin_tenant_context(TENANT):
        pass
    assert rec.connect_kwargs and all("options" not in k for k in rec.connect_kwargs)


@pytest.mark.parametrize("pooled", [False, True], ids=["connect", "pool"])
def test_env_override_reaches_the_connection(
    rec: Recorder, pooled: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(ENV_VAR, "2500")
    store = _store(rec, pooled)
    with store.begin_tenant_context(TENANT):
        pass
    assert _timeouts(rec) == [("SET LOCAL statement_timeout = 2500", True)]


def test_constructor_argument_wins_over_env(
    rec: Recorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(ENV_VAR, "2500")
    store = _store(rec, pooled=False, statement_timeout_ms=400)
    with store.begin_tenant_context(TENANT):
        pass
    assert _timeouts(rec) == [("SET LOCAL statement_timeout = 400", True)]


def test_zero_disables_the_bound(rec: Recorder) -> None:
    store = _store(rec, pooled=False, statement_timeout_ms=0)
    with store.begin_tenant_context(TENANT):
        pass
    assert _timeouts(rec) == []


def test_tighter_role_value_is_kept(rec: Recorder) -> None:
    rec.session_timeout = "1000"
    store = _store(rec, pooled=False)
    with store.begin_tenant_context(TENANT):
        pass
    assert _timeouts(rec) == []


def test_bootstrap_is_not_bounded(rec: Recorder) -> None:
    _store(rec, pooled=False).bootstrap()
    assert _timeouts(rec) == []


def test_bad_explicit_value_is_refused(rec: Recorder) -> None:
    with pytest.raises(ValueError, match="statement_timeout_ms"):
        _store(rec, pooled=False, statement_timeout_ms=-1)


@pytest.mark.parametrize("pooled", [False, True], ids=["connect", "pool"])
def test_query_canceled_becomes_the_named_error(rec: Recorder, pooled: bool) -> None:
    store = _store(rec, pooled, statement_timeout_ms=800)
    with pytest.raises(MetadataQueryTimeoutError) as info:
        with store.begin_tenant_context(TENANT):
            raise psycopg.errors.QueryCanceled(
                "canceling statement due to statement timeout\n"
                "CONTEXT: SQL statement \"SELECT * FROM runs WHERE tenant_id = ...\""
            )
    err = info.value
    assert isinstance(err, StatementTimeoutError)
    assert err.timeout_ms == 800 and "800 ms" in str(err)
    assert "SELECT" not in str(err) and "runs" not in str(err)
    assert err.__cause__ is None and err.__suppress_context__ is True
    # The transaction ended and the connection was released anyway.
    assert rec.events[-2:] == ["end", "returned" if pooled else "close"]


def test_other_errors_propagate_unchanged(rec: Recorder) -> None:
    store = _store(rec, pooled=False)
    boom = psycopg.errors.UndefinedTable("relation runs does not exist")
    with pytest.raises(psycopg.errors.UndefinedTable) as info:
        with store.begin_tenant_context(TENANT):
            raise boom
    assert info.value is boom


def test_with_pool_validates_before_opening(monkeypatch: pytest.MonkeyPatch) -> None:
    psycopg_pool = pytest.importorskip("psycopg_pool")

    def must_not_open(*_: Any, **__: Any) -> None:
        raise AssertionError("pool opened before validating statement_timeout_ms")

    monkeypatch.setattr(psycopg_pool, "ConnectionPool", must_not_open)
    with pytest.raises(ValueError, match="statement_timeout_ms"):
        PostgresMetadataStore.with_pool(DSN, statement_timeout_ms=-1)


# ── real Postgres ────────────────────────────────────────────────────────────


def test_real_postgres_cancels_and_the_bound_does_not_leak(postgres_url: str) -> None:
    store = PostgresMetadataStore(postgres_url, statement_timeout_ms=100)
    with pytest.raises(MetadataQueryTimeoutError):
        with store.begin_tenant_context(TENANT):
            store._conn().execute("SELECT pg_sleep(2)")
    # A fresh context gets a fresh bound; a fast statement succeeds.
    with store.begin_tenant_context(TENANT):
        row = store._conn().execute("SHOW statement_timeout").fetchone()
    assert row is not None and row["statement_timeout"] == "100ms"
