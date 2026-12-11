"""A superuser app role skips row-level security, so the role audit must say so.

Postgres never applies row security to a superuser, ``FORCE ROW LEVEL SECURITY``
included. ``verify_role_split`` read only ``rolbypassrls``, so a ``novafabric_app``
that was ``SUPERUSER NOBYPASSRLS`` was reported as not bypassing, and the restore's
RLS step passed while tenant isolation was not enforced at all.

The fake connection returns the rows it is given, whatever the SQL says.
"""

from __future__ import annotations

from typing import Any

import psycopg
import pytest

from novafabric.metadata_store.rls import verify_role_split


class _Result:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self._rows = rows

    def fetchall(self) -> list[tuple[Any, ...]]:
        return list(self._rows)


class _Conn:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self.rows = rows
        self.sql: list[str] = []

    def execute(self, sql: str, params: Any = None) -> _Result:
        self.sql.append(sql)
        return _Result(self.rows)


def _audit(rows: list[tuple[Any, ...]]) -> dict[str, Any]:
    return verify_role_split(_Conn(rows))  # type: ignore[arg-type]


def test_the_healthy_split_still_reads_as_healthy() -> None:
    result = _audit([("novafabric_app", False, False), ("novafabric_migrator", True, False)])
    assert result == {"novafabric_app_bypassrls": False, "novafabric_migrator_bypassrls": True}


def test_a_superuser_app_role_bypasses_even_without_bypassrls() -> None:
    result = _audit([("novafabric_app", False, True), ("novafabric_migrator", True, False)])
    assert result["novafabric_app_bypassrls"] is True


def test_bypassrls_alone_still_bypasses() -> None:
    assert _audit([("novafabric_app", True, False)])["novafabric_app_bypassrls"] is True


@pytest.mark.parametrize("row", [("novafabric_app", None, False), ("novafabric_app", False, None)])
def test_an_unknown_attribute_counts_as_bypassing(row: tuple[Any, ...]) -> None:
    assert _audit([row])["novafabric_app_bypassrls"] is True


def test_a_missing_app_role_is_left_out() -> None:
    assert "novafabric_app_bypassrls" not in _audit([("novafabric_migrator", True, False)])


def test_the_query_reads_rolsuper() -> None:
    conn = _Conn([])
    verify_role_split(conn)  # type: ignore[arg-type]
    assert "rolsuper" in conn.sql[0]


def test_restore_fails_when_the_app_role_is_a_superuser(postgres_url: str) -> None:
    """End to end: bootstrap, make the app role a superuser, run the restore check."""
    from novafabric.backup.restore import _verify_pg_rls
    from novafabric.metadata_store.postgres import PostgresMetadataStore

    PostgresMetadataStore(dsn=postgres_url).bootstrap()
    with psycopg.connect(postgres_url, autocommit=True) as conn:
        conn.execute("ALTER ROLE novafabric_app SUPERUSER")
    try:
        step = _verify_pg_rls(postgres_url)
    finally:
        with psycopg.connect(postgres_url, autocommit=True) as conn:
            conn.execute("ALTER ROLE novafabric_app NOSUPERUSER")
    assert step.ok is False
