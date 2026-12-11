"""The shared Postgres ``statement_timeout`` helper.

Pure unit tests: a recording fake connection stands in for psycopg, so nothing
here needs a database. The real-Postgres proofs are in
``tests/metadata_store/test_statement_timeout.py`` and
``tests/lineage/test_postgres_backend.py`` (container tier).
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest

from novafabric._pg_statement_timeout import (
    DEFAULT_STATEMENT_TIMEOUT_MS,
    ENV_VAR,
    StatementTimeoutError,
    apply_local_statement_timeout,
    is_statement_timeout,
    resolve_statement_timeout_ms,
)

psycopg = pytest.importorskip("psycopg")


class _Cursor:
    def __init__(self, row: Any) -> None:
        self._row = row

    def fetchone(self) -> Any:
        return self._row


class _Conn:
    """Records each statement; answers the ``pg_settings`` read with *current*."""

    def __init__(self, current: Any) -> None:
        self.current = current
        self.statements: list[str] = []

    def execute(self, query: str, params: Any = None) -> _Cursor:
        self.statements.append(query)
        if "pg_settings" in query:
            return _Cursor(self.current)
        return _Cursor(None)

    @contextmanager
    def transaction(self) -> Iterator[None]:
        yield


# ── resolve_statement_timeout_ms ─────────────────────────────────────────────


def test_default_is_thirty_seconds_when_unset() -> None:
    assert DEFAULT_STATEMENT_TIMEOUT_MS == 30_000
    assert resolve_statement_timeout_ms(environ={}) == 30_000


def test_blank_env_means_the_default() -> None:
    assert resolve_statement_timeout_ms(environ={ENV_VAR: "  "}) == 30_000


def test_env_overrides_the_default() -> None:
    assert resolve_statement_timeout_ms(environ={ENV_VAR: "1500"}) == 1500


def test_env_zero_disables_the_bound() -> None:
    assert resolve_statement_timeout_ms(environ={ENV_VAR: "0"}) == 0


def test_env_is_read_from_os_environ_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ENV_VAR, "4321")
    assert resolve_statement_timeout_ms() == 4321


@pytest.mark.parametrize("raw", ["30s", "abc", "-1", "1.5"])
def test_bad_env_falls_back_to_the_default_with_a_warning(
    raw: str, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger="novafabric._pg_statement_timeout"):
        value = resolve_statement_timeout_ms(environ={ENV_VAR: raw})
    # Fail-safe: a typo keeps the bound, it never removes it.
    assert value == DEFAULT_STATEMENT_TIMEOUT_MS
    assert ENV_VAR in caplog.text


def test_explicit_value_wins_over_env() -> None:
    assert resolve_statement_timeout_ms(250, environ={ENV_VAR: "9999"}) == 250


def test_explicit_zero_disables() -> None:
    assert resolve_statement_timeout_ms(0, environ={ENV_VAR: "9999"}) == 0


@pytest.mark.parametrize("bad", [-1, True, 1.5, "100"])
def test_explicit_bad_value_is_refused(bad: Any) -> None:
    with pytest.raises(ValueError, match="statement_timeout_ms"):
        resolve_statement_timeout_ms(bad)


# ── apply_local_statement_timeout ────────────────────────────────────────────


def test_sets_the_bound_when_the_session_has_none() -> None:
    conn = _Conn(("0",))
    assert apply_local_statement_timeout(conn, 30_000) is True
    assert conn.statements[-1] == "SET LOCAL statement_timeout = 30000"
    # Transaction-scoped only: no session SET, no SET without LOCAL.
    assert not any(s.upper().startswith("SET STATEMENT_TIMEOUT") for s in conn.statements)


def test_reads_a_dict_row() -> None:
    conn = _Conn({"setting": "0"})
    assert apply_local_statement_timeout(conn, 500) is True
    assert conn.statements[-1] == "SET LOCAL statement_timeout = 500"


def test_never_loosens_a_tighter_operator_value() -> None:
    conn = _Conn(("5000",))
    assert apply_local_statement_timeout(conn, 30_000) is False
    assert not any(s.startswith("SET LOCAL") for s in conn.statements)


def test_an_equal_operator_value_is_left_alone() -> None:
    conn = _Conn(("30000",))
    assert apply_local_statement_timeout(conn, 30_000) is False


def test_tightens_a_looser_operator_value() -> None:
    conn = _Conn(("600000",))
    assert apply_local_statement_timeout(conn, 30_000) is True
    assert conn.statements[-1] == "SET LOCAL statement_timeout = 30000"


@pytest.mark.parametrize("row", [None, ("not-a-number",), (None,)])
def test_unreadable_session_value_applies_the_bound(row: Any) -> None:
    conn = _Conn(row)
    assert apply_local_statement_timeout(conn, 30_000) is True
    assert conn.statements[-1] == "SET LOCAL statement_timeout = 30000"


def test_zero_issues_no_statement_at_all() -> None:
    conn = _Conn(("0",))
    assert apply_local_statement_timeout(conn, 0) is False
    assert conn.statements == []


# ── is_statement_timeout + the error ─────────────────────────────────────────


def test_query_canceled_is_a_statement_timeout() -> None:
    assert is_statement_timeout(psycopg.errors.QueryCanceled("canceling statement"))


@pytest.mark.parametrize(
    "exc",
    [
        psycopg.errors.OperationalError("x"),
        psycopg.errors.UndefinedTable("x"),
        ValueError("57014"),
        RuntimeError(),
    ],
)
def test_other_errors_are_not(exc: BaseException) -> None:
    assert not is_statement_timeout(exc)


def test_error_message_names_the_bound_and_the_setting() -> None:
    err = StatementTimeoutError("A lineage query", 1500)
    assert err.timeout_ms == 1500
    assert "1500 ms" in str(err)
    assert ENV_VAR in str(err)
    assert "57014" in str(err)


def test_error_message_when_the_bound_is_off() -> None:
    msg = str(StatementTimeoutError("A query", 0))
    assert f"{ENV_VAR}=0" in msg
    assert "0 ms" not in msg
