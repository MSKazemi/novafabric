"""Registry migrations started together on one Postgres database all succeed."""

from __future__ import annotations

import os
import subprocess
import sys
import time
import uuid
from collections.abc import Iterator

import psycopg
import pytest
from psycopg import sql

_STARTS = 4
#: Alembic's context is one per process, so each start is a process, as an init container is.
_UPGRADE = (
    "import sys, time\n"
    "from novafabric.migrations.registry_track import upgrade_registry_to_head\n"
    "import alembic.command, psycopg, sqlalchemy.dialects.postgresql.psycopg\n"
    "time.sleep(max(0.0, float(sys.argv[2]) - time.time()))\n"
    "upgrade_registry_to_head('postgres', sys.argv[1])\n"
)


@pytest.fixture()
def new_database(postgres_url: str) -> Iterator[str]:
    name = f"registry_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(postgres_url, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    parts = psycopg.conninfo.conninfo_to_dict(postgres_url)
    yield "postgresql://{user}:{password}@{host}:{port}/".format(**parts) + name
    with psycopg.connect(postgres_url, autocommit=True) as admin:
        admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


def test_pg_concurrent_registry_upgrades_all_succeed(new_database: str) -> None:
    at = str(time.time() + 8)
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(p for p in sys.path if p)}
    started = [
        subprocess.Popen(
            [sys.executable, "-c", _UPGRADE, new_database, at],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
        for _ in range(_STARTS)
    ]
    ended = [(p.communicate(timeout=120)[1][-300:], p.returncode) for p in started]

    assert [code for _, code in ended] == [0] * _STARTS, ended
