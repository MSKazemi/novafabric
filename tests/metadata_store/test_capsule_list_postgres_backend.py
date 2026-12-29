"""``GET /v0/capsules`` from 16 clients at once, with the postgres backend on a real server.

The list itself reads the SQLite index with either backend; the postgres backend adds the
start-up schema guard and the readiness checks, which need a database that is really there.
"""

from __future__ import annotations

import sqlite3
import threading
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from functools import partial
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")
psycopg = pytest.importorskip("psycopg")

import yaml  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from psycopg import sql  # noqa: E402

from novafabric._sqlite_util import connect_sqlite  # noqa: E402
from novafabric.migrations.registry_track import upgrade_registry_to_head  # noqa: E402
from novafabric.server import capsule_index  # noqa: E402
from novafabric.server.app import create_app  # noqa: E402
from novafabric.server.config import ServerConfig  # noqa: E402

CLIENTS = 16


@pytest.fixture()
def migrated_database(postgres_url: str) -> Iterator[str]:
    """A database of its own at the registry head: other tests expect an empty one."""
    name = f"caplist_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(postgres_url, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    parts = psycopg.conninfo.conninfo_to_dict(postgres_url)
    dsn = "postgresql://{user}:{password}@{host}:{port}/".format(**parts) + name
    upgrade_registry_to_head("postgres", dsn)
    yield dsn
    with psycopg.connect(postgres_url, autocommit=True) as admin:
        admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


def _capsule(root: Path, run_id: str) -> None:
    (root / run_id).mkdir()
    (root / run_id / "capsule.yaml").write_text(yaml.safe_dump({
        "run_id": run_id, "status": "success", "exit_code": 0, "command": ["true"],
        "created_at": "2026-04-15T10:00:00+00:00",
    }))


def _sixteen(client: TestClient) -> list[tuple[int, Any]]:
    """The answer of ``GET /v0/capsules`` to 16 clients released together."""
    gate = threading.Barrier(CLIENTS)

    def listed(_: int) -> tuple[int, Any]:
        gate.wait(timeout=30)
        answer = client.get("/v0/capsules?limit=500")
        if answer.status_code != 200:
            return answer.status_code, answer.text
        body = answer.json()
        return 200, (sorted(item["run_id"] for item in body["items"]), body["total"])

    with ThreadPoolExecutor(max_workers=CLIENTS) as clients:
        return list(clients.map(listed, range(CLIENTS)))


def test_sixteen_clients_list_capsules_with_a_real_postgres_backend(
    migrated_database: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "capsules"
    root.mkdir()
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(root))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.setattr(
        capsule_index, "connect_sqlite", partial(connect_sqlite, busy_timeout_ms=50)
    )
    monkeypatch.setattr(capsule_index, "_COPY_WAIT_MS", 50)
    db = tmp_path / "registry.db"
    config = ServerConfig(
        db_path=str(db),
        insecure_no_auth=True,
        backend="postgres",
        postgres_dsn=migrated_database,
    )
    stored: list[str] = []

    with TestClient(create_app(config), raise_server_exceptions=False) as client:
        checks = client.get("/readyz").json()["checks"]
        assert (checks["db"], checks["migrations"]) == ("ok", "ok"), checks

        # Three rounds, each with capsules the index has not seen.
        for round_ in range(3):
            for n in range(5):
                stored.append(f"run-{round_}-{n}")
                _capsule(root, stored[-1])
            assert _sixteen(client) == [(200, (sorted(stored), len(stored)))] * CLIENTS

        # And while another connection holds the index's write lock.
        stored.append("run-locked")
        _capsule(root, stored[-1])
        with closing(sqlite3.connect(db, isolation_level=None)) as other:
            other.execute("BEGIN IMMEDIATE")
            try:
                answers = _sixteen(client)
            finally:
                other.execute("ROLLBACK")
        assert answers == [(200, (sorted(stored), len(stored)))] * CLIENTS
