"""``v002`` and ``v004`` keep a run that is committed while they rebuild ``runs``.

Both copy ``runs`` into a new table and drop the old one. A run committed after the
copy began was not in the copy and went with the old table; the upgrade exited 0.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo

from novafabric.metadata_store.cli import run_alembic_upgrade
from novafabric.metadata_store.migrations._copy_guard import lock_against_writes

_WAITING = (
    "SELECT count(*) FROM pg_stat_activity"
    " WHERE datname = current_database() AND wait_event_type = 'Lock'"
)


@pytest.fixture()
def own_database(postgres_url: str) -> Iterator[str]:
    """A database of its own: this test migrates from an early revision."""
    name = f"rebuild_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(postgres_url, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    yield make_conninfo(postgres_url, dbname=name)
    with psycopg.connect(postgres_url, autocommit=True) as admin:
        admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


def _dsn_url(conninfo: str) -> str:
    """Alembic takes a URL, not a libpq keyword string."""
    parts = psycopg.conninfo.conninfo_to_dict(conninfo)
    return "postgresql://{user}:{password}@{host}:{port}/{dbname}".format(**parts)


@pytest.mark.parametrize(("before", "target"), [("v001", "v002"), ("v003", "v004")])
def test_pg_a_run_committed_during_the_rebuild_is_kept(
    own_database: str, before: str, target: str
) -> None:
    url = _dsn_url(own_database)
    ok, detail = run_alembic_upgrade("postgres", dsn=url, revision=before)
    assert ok, detail
    runs = [uuid.uuid4(), uuid.uuid4()]
    insert = "INSERT INTO runs (run_id, tenant_id, started_at) VALUES (%s, %s, now())"
    with psycopg.connect(own_database) as conn:
        conn.execute(insert, (runs[0], uuid.uuid4()))

    with (
        ThreadPoolExecutor(max_workers=1) as pool,
        psycopg.connect(own_database) as writer,
        psycopg.connect(own_database, autocommit=True) as watch,
    ):
        writer.execute(insert, (runs[1], uuid.uuid4()))  # not committed yet
        upgrade = pool.submit(run_alembic_upgrade, "postgres", dsn=url, revision=target)
        try:
            deadline = time.monotonic() + 60
            while watch.execute(_WAITING).fetchone() == (0,):
                assert not upgrade.done(), upgrade.result()
                assert time.monotonic() < deadline, "the upgrade never waited for the writer"
                time.sleep(0.05)
        finally:
            writer.commit()
        ok, detail = upgrade.result(timeout=120)

    assert ok, detail
    with psycopg.connect(own_database) as conn:
        kept = {row[0] for row in conn.execute("SELECT run_id FROM runs")}
    assert kept == set(runs)


def test_the_lock_takes_only_a_plain_table_name() -> None:
    with pytest.raises(ValueError, match="plain table name"):
        lock_against_writes(None, "runs; DROP TABLE x")
