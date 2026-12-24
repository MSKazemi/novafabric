"""Servers and init containers started together on a new Postgres database all succeed."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import psycopg
import pytest
from psycopg import sql

from novafabric.metadata_store.postgres import PostgresMetadataStore

_STARTS = 8


@pytest.fixture()
def new_database(postgres_url: str) -> Iterator[str]:
    name = f"first_{uuid.uuid4().hex[:12]}"
    # Roles are shared by the whole server: create them now, so only the tables race.
    PostgresMetadataStore(postgres_url).bootstrap()
    with psycopg.connect(postgres_url, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    parts = psycopg.conninfo.conninfo_to_dict(postgres_url)
    yield "postgresql://{user}:{password}@{host}:{port}/".format(**parts) + name
    with psycopg.connect(postgres_url, autocommit=True) as admin:
        admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


def _together(start: Callable[[], object]) -> list[str]:
    """Run *start* in ``_STARTS`` threads at once; the errors, one line each."""
    gate = Barrier(_STARTS)

    def one(_: int) -> str | None:
        gate.wait(timeout=30)
        try:
            start()
        except psycopg.Error as exc:
            return type(exc).__name__
        return None

    with ThreadPoolExecutor(max_workers=_STARTS) as pool:
        return [error for error in pool.map(one, range(_STARTS)) if error]


def test_pg_concurrent_first_bootstraps_all_succeed(new_database: str) -> None:
    assert _together(lambda: PostgresMetadataStore(new_database).bootstrap()) == []
