"""The server and dashboard delete routes clear the rows ``nova capsule delete`` clears."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.lineage._store import LineageStore  # noqa: E402
from novafabric.lineage._types import LineageEdge, node_from_edge_dict  # noqa: E402
from novafabric.serve.app import create_app as create_dashboard  # noqa: E402
from novafabric.server import deps  # noqa: E402
from novafabric.server.app import create_app as create_server  # noqa: E402
from novafabric.server.config import ServerConfig  # noqa: E402

RUN = "01M5JDD2Y0VKD0XK5YZ4CZNND8"
KEPT = "cap-kept"
TOKEN = "local-token-" + "a" * 32
HEADERS = {"host": "127.0.0.1:4321", "authorization": f"Bearer {TOKEN}"}


def _seed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """One capsule, plus lineage, metadata and query-cache rows for it and another run."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    for var in ("NOVAFABRIC_DB_PATH", "NOVAFABRIC_METADATA_DB_PATH", "NOVAFABRIC_CAPSULE_DIR"):
        monkeypatch.delenv(var, raising=False)
    capsules = home / "capsules"
    (capsules / RUN).mkdir(parents=True)
    (capsules / RUN / "capsule.yaml").write_text(f"run_id: {RUN}\n")
    # A registry database that is not the default one, as `--db` / server.db_path gives.
    with LineageStore(tmp_path / "server.db") as store:
        for run_id in (RUN, KEPT):
            edge = LineageEdge(
                edge_id=f"e-{run_id}",
                source={"kind": "run", "ref": run_id},
                target={"kind": "model", "ref": f"local:{run_id}-asset"},
                edge_type="consumed",
                confidence="observed",
                capsule_run_id=run_id,
            )
            nodes = [node_from_edge_dict(d) for d in (edge.source, edge.target)]
            store.replace_capsule_lineage(nodes, [edge], run_id)
    with sqlite3.connect(home / "metadata.db") as meta:
        meta.execute("CREATE TABLE runs (run_id TEXT, tenant_id TEXT)")
        meta.executemany("INSERT INTO runs VALUES (?, 't')", [(RUN,), (KEPT,)])
    meta.close()
    with sqlite3.connect(home / "query-index.db") as cache:
        cache.execute("CREATE TABLE capsules (capsule_key TEXT)")
        cache.executemany(
            "INSERT INTO capsules VALUES (?)",
            [(f"{capsules.resolve()}/{name}",) for name in (RUN, KEPT)],
        )
    cache.close()
    return capsules


def _column(db: Path, sql: str) -> list[str]:
    conn = sqlite3.connect(db)
    try:
        return sorted(str(row[0]).rsplit("/", 1)[-1] for row in conn.execute(sql))
    finally:
        conn.close()


def _runs_with_rows(tmp_path: Path) -> tuple[list[str], list[str], list[str]]:
    home = tmp_path / "home"
    return (
        _column(tmp_path / "server.db", "SELECT capsule_run_id FROM lineage_edges"),
        _column(home / "metadata.db", "SELECT run_id FROM runs"),
        _column(home / "query-index.db", "SELECT capsule_key FROM capsules"),
    )


def _delete(tmp_path: Path, capsules: Path, route: str) -> Any:
    if route == "dashboard":
        app = create_dashboard(
            capsule_dir=capsules, token=TOKEN, db_path=tmp_path / "server.db", static_dir=None
        )
    else:
        config = ServerConfig.model_validate({"db_path": str(tmp_path / "server.db")})
        config.local_token = TOKEN
        app = create_server(config)
        app.dependency_overrides[deps.get_capsule_dir] = lambda: capsules
    with TestClient(app, base_url="http://127.0.0.1:4321") as client:
        if route == "dashboard":
            return client.delete(f"/api/runs/{RUN}", headers=HEADERS)
        if route == "v0":
            return client.delete(f"/v0/capsules/{RUN}", headers=HEADERS)
        return client.post("/v0/capsules/bulk-delete", json={"run_ids": [RUN]}, headers=HEADERS)


@pytest.mark.parametrize("route", ["dashboard", "v0", "bulk"])
def test_a_delete_route_clears_the_runs_rows_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    capsules = _seed(tmp_path, monkeypatch)

    res = _delete(tmp_path, capsules, route)

    assert res.status_code == 200, res.text
    assert not (capsules / RUN).exists()
    assert _runs_with_rows(tmp_path) == ([KEPT], [KEPT], [KEPT])


@pytest.mark.parametrize("route", ["dashboard", "v0", "bulk"])
def test_a_delete_route_keeps_everything_when_a_store_cannot_be_cleared(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    capsules = _seed(tmp_path, monkeypatch)
    (tmp_path / "home" / "metadata.db").write_text("not a database " * 100)

    res = _delete(tmp_path, capsules, route)

    assert (capsules / RUN).is_dir()
    if route == "bulk":
        assert res.json()["results"][0]["outcome"] == "error", res.text
    else:
        assert res.status_code == 500, res.text
    edges = _column(tmp_path / "server.db", "SELECT capsule_run_id FROM lineage_edges")
    assert edges == sorted([RUN, KEPT])
