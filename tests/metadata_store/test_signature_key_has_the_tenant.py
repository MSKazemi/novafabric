"""Two tenants that hold the same run each keep their signature of it."""

from __future__ import annotations

import sqlite3
import uuid
import warnings
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest
from psycopg import sql

from novafabric.metadata_store.cli import run_alembic_upgrade
from novafabric.metadata_store.postgres import PostgresMetadataStore
from novafabric.metadata_store.sqlite import SQLiteMetadataStore

RUN, A, B = uuid.UUID(int=1), uuid.UUID(int=2), uuid.UUID(int=3)
_ROWS = "SELECT tenant_id, signature_hash, payload_json FROM signatures ORDER BY 1, 2"
_ADD = "INSERT INTO signatures (run_id, tenant_id, signature_hash, payload_json) VALUES "
#: As v0.122.0 created it.
_OLD_TABLE = """
CREATE TABLE signatures (
    run_id {id}, tenant_id {id}, signature_hash TEXT, payload_json {json},
    PRIMARY KEY (run_id, signature_hash)
)
"""


@pytest.fixture()
def own_database(postgres_url: str) -> Iterator[str]:
    name = f"sigkey_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(postgres_url, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    parts = psycopg.conninfo.conninfo_to_dict(postgres_url)
    yield "postgresql://{user}:{password}@{host}:{port}/".format(**parts) + name
    with psycopg.connect(postgres_url, autocommit=True) as admin:
        admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


def _sign(dsn: str, tenant: uuid.UUID) -> None:
    with PostgresMetadataStore(dsn).begin_tenant_context(tenant) as ctx:
        ctx.record_signature(RUN, tenant, "sig", {"by": str(tenant)})


def _pg_rows(dsn: str) -> list[tuple[object, ...]]:
    with psycopg.connect(dsn) as conn:
        return conn.execute(_ROWS).fetchall()


def test_pg_upgrade_from_v005_keeps_the_rows_and_stores_a_second_tenant(own_database: str) -> None:
    ok, detail = run_alembic_upgrade("postgres", dsn=own_database, revision="v005")
    assert ok, detail
    with psycopg.connect(own_database) as conn:
        conn.execute(_ADD + "(%s, %s, 'sig', '{}'), (%s, %s, 'other', '{}')", (RUN, A, RUN, A))

    ok, detail = run_alembic_upgrade("postgres", dsn=own_database, revision="head")
    assert ok, detail
    for _ in range(2):  # and it stays idempotent
        _sign(own_database, B)

    assert _pg_rows(own_database) == [
        (A, "other", {}),
        (A, "sig", {}),
        (B, "sig", {"by": str(B)}),
    ]


def test_pg_bootstrap_rekeys_a_table_an_earlier_server_made(own_database: str) -> None:
    with psycopg.connect(own_database) as conn:
        conn.execute(_OLD_TABLE.format(id="UUID", json="JSONB"))
        conn.execute(_ADD + "(%s, %s, 'sig', '{}')", (RUN, A))

    for _ in range(2):
        PostgresMetadataStore(own_database).bootstrap()
    _sign(own_database, B)

    assert [row[0] for row in _pg_rows(own_database)] == [A, B]


@pytest.mark.parametrize("how", ["bootstrap", "nova db upgrade"])
def test_pg_a_row_with_no_tenant_is_counted_and_nothing_changes(
    own_database: str, how: str
) -> None:
    if how == "bootstrap":  # the tables of an earlier server start have no NOT NULL
        with psycopg.connect(own_database) as conn:
            conn.execute(_OLD_TABLE.format(id="UUID", json="JSONB"))
    else:
        ok, detail = run_alembic_upgrade("postgres", dsn=own_database, revision="v005")
        assert ok, detail
    with psycopg.connect(own_database) as conn:
        conn.execute("ALTER TABLE signatures ALTER tenant_id DROP NOT NULL")
        conn.execute(
            _ADD + "(%s, %s, 'sig', '{}'), (%s, NULL, 'x', '{}'), (%s, NULL, 'y', '{}')",
            (RUN, A, RUN, RUN),
        )
    before = _pg_rows(own_database)

    if how == "bootstrap":
        with pytest.raises(psycopg.errors.NotNullViolation) as caught:
            PostgresMetadataStore(own_database).bootstrap()
        detail = str(caught.value)
    else:
        ok, detail = run_alembic_upgrade("postgres", dsn=own_database, revision="head")
        assert not ok

    assert "signatures holds 2 row(s) with no tenant_id" in detail
    assert "Nothing was changed" in detail
    assert _pg_rows(own_database) == before
    with psycopg.connect(own_database) as conn:
        key = conn.execute(
            "SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = 'signatures_pkey'"
        ).fetchone()
        assert key == ("PRIMARY KEY (run_id, signature_hash)",)
        conn.execute("UPDATE signatures SET tenant_id = %s WHERE tenant_id IS NULL", (B,))
    PostgresMetadataStore(own_database).bootstrap()  # and what the message says to do works
    assert len(_pg_rows(own_database)) == 3


def test_pg_migrate_to_postgres_copies_nothing_when_a_row_has_no_tenant(
    own_database: str, old_file: Path
) -> None:
    from typer.testing import CliRunner

    from novafabric.metadata_store.cli import metadata_db_app

    before = old_file.read_bytes()
    result = CliRunner().invoke(
        metadata_db_app,
        ["migrate-to-postgres", "--source", str(old_file), "--target", own_database],
    )

    assert result.exit_code == 1, result.output
    assert "signatures 1" in result.output
    assert "Nothing was copied or changed" in result.output
    assert old_file.read_bytes() == before
    with psycopg.connect(own_database) as conn:
        assert conn.execute("SELECT to_regclass('signatures')").fetchone() == (None,)


def test_pg_downgrade_names_the_signature_that_does_not_fit(own_database: str) -> None:
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy import create_engine

    from novafabric.metadata_store.dsn import to_sqlalchemy_url
    from novafabric.metadata_store.migrations.postgres.versions import (
        v006_signatures_tenant_key as v006,
    )

    def downgrade() -> None:
        with engine.begin() as connection:
            with Operations.context(MigrationContext.configure(connection)):
                v006.downgrade()

    PostgresMetadataStore(own_database).bootstrap()
    _sign(own_database, A)
    _sign(own_database, B)
    engine = create_engine(to_sqlalchemy_url(own_database))
    try:
        with pytest.raises(Exception, match=f"{RUN}, sig"):
            downgrade()
        assert [row[0] for row in _pg_rows(own_database)] == [A, B]

        with psycopg.connect(own_database) as conn:
            conn.execute("DELETE FROM signatures WHERE tenant_id = %s", (B,))
        downgrade()
        assert [row[0] for row in _pg_rows(own_database)] == [A]
    finally:
        engine.dispose()


def test_v006_blocks_writers_before_it_changes_the_key(monkeypatch: pytest.MonkeyPatch) -> None:
    from novafabric.metadata_store.migrations.postgres.versions import (
        v006_signatures_tenant_key as v006,
    )

    for step in (v006.upgrade, v006.downgrade):
        ran: list[str] = []
        monkeypatch.setattr(v006, "op", type("Op", (), {"execute": staticmethod(ran.append)}))
        step()
        assert ran[0] == "LOCK TABLE signatures IN SHARE ROW EXCLUSIVE MODE"
        assert "ALTER TABLE signatures" in ran[1]


@pytest.fixture()
def old_file(tmp_path: Path) -> Path:
    """A metadata.db of v0.122.0 with two signatures of one tenant and a row without one."""
    path = tmp_path / "metadata.db"
    conn = sqlite3.connect(path)
    conn.execute(_OLD_TABLE.format(id="TEXT", json="TEXT"))
    conn.executemany(
        _ADD + "(?, ?, ?, '{}')",
        [(str(RUN), str(A), "sig"), (str(RUN), str(A), "other"), (str(RUN), None, "none")],
    )
    conn.commit()
    conn.close()
    return path


def _store(path: Path) -> SQLiteMetadataStore:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        store = SQLiteMetadataStore(path)
    store.bootstrap()
    return store


def _file_rows(path: Path) -> list[tuple[object, ...]]:
    conn = sqlite3.connect(path)
    try:
        return conn.execute(_ROWS).fetchall()
    finally:
        conn.close()


def test_an_older_local_file_keeps_every_row_and_stores_a_second_tenant(old_file: Path) -> None:
    before = _file_rows(old_file)

    _store(old_file)
    store = _store(old_file)
    assert _file_rows(old_file) == before
    for _ in range(2):
        store.record_signature(RUN, B, "sig", {})

    assert _file_rows(old_file) == [*before, (str(B), "sig", "{}")]


def test_pg_migrate_to_postgres_copies_both_into_an_older_database(
    own_database: str, old_file: Path
) -> None:
    from typer.testing import CliRunner

    from novafabric.metadata_store.cli import metadata_db_app

    with psycopg.connect(own_database) as conn:
        conn.execute(_OLD_TABLE.format(id="UUID", json="JSONB"))
    conn = sqlite3.connect(old_file)
    conn.execute("DELETE FROM signatures WHERE tenant_id IS NULL")
    conn.commit()
    conn.close()
    _store(old_file).record_signature(RUN, B, "sig", {})

    result = CliRunner().invoke(
        metadata_db_app,
        ["migrate-to-postgres", "--source", str(old_file), "--target", own_database],
    )

    assert result.exit_code == 0, result.output
    assert [row[:2] for row in _pg_rows(own_database)] == [(A, "other"), (A, "sig"), (B, "sig")]


@pytest.mark.parametrize("stop_at", ["CREATE", "INSERT", "DROP", "ALTER", "COMMIT"])
def test_a_rebuild_stopped_part_way_leaves_the_old_table(old_file: Path, stop_at: str) -> None:
    from novafabric.metadata_store._signature_key import TENANT_KEY, rekey_sqlite_signatures

    class Stopped(sqlite3.Connection):
        def execute(self, statement: str, *args: object) -> sqlite3.Cursor:  # type: ignore[override]
            if statement.startswith(stop_at):
                raise KeyboardInterrupt
            return super().execute(statement, *args)

    before = _file_rows(old_file)
    conn = sqlite3.connect(old_file, factory=Stopped)
    with pytest.raises(KeyboardInterrupt):
        rekey_sqlite_signatures(conn, TENANT_KEY)
        conn.execute("COMMIT")
    conn.close()  # without a commit, as a crash leaves it

    assert _file_rows(old_file) == before
    _store(old_file).record_signature(RUN, B, "sig", {})
    assert len(_file_rows(old_file)) == len(before) + 1


def test_the_sqlite_migration_does_the_same_and_its_downgrade_names_the_row(
    old_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.metadata_store._signature_key import (
        OLD_KEY,
        SignatureKeyError,
        rekey_sqlite_signatures,
    )

    before = _file_rows(old_file)
    monkeypatch.setenv("NOVAFABRIC_METADATA_DB_PATH", str(old_file))
    ok, detail = run_alembic_upgrade("sqlite")
    assert ok, detail
    assert _file_rows(old_file) == before

    conn = sqlite3.connect(old_file)
    conn.execute(_ADD + "(?, ?, 'sig', '{}')", (str(RUN), str(B)))
    conn.commit()
    with pytest.raises(SignatureKeyError, match=f"{RUN}, sig"):
        rekey_sqlite_signatures(conn, OLD_KEY)
    conn.rollback()
    conn.close()
    assert len(_file_rows(old_file)) == len(before) + 1
