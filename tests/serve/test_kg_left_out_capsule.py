"""A capsule the graph leaves out is named in the log and in every answer about its status."""
from __future__ import annotations

import json
import logging
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("kuzu")

from fastapi.testclient import TestClient  # noqa: E402
from typer.testing import CliRunner  # noqa: E402

from novafabric.cli.main import app as cli  # noqa: E402
from novafabric.kg.isolated import CRASH_LOOP_LIMIT  # noqa: E402
from novafabric.kg.store import KGStore  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "kg-left-out-token"
AUTH = {"host": "127.0.0.1:4321", "authorization": f"Bearer {TOKEN}"}


def _capsule(runs: Path, run_id: str) -> Path:
    capsule = runs / run_id
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text(f"run_id: {run_id}\n", encoding="utf-8")
    event = {"event_type": "ModelCallCompleted", "agent_id": run_id, "model_id": "m"}
    (capsule / "model-calls.jsonl").write_text(json.dumps(event) + "\n", encoding="utf-8")
    return capsule


@pytest.fixture
def kg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A real worker that is killed while it ingests a capsule named ``bad*``."""
    path = tmp_path / "kg" / "nova_kg.kuzu"
    monkeypatch.setenv("NOVA_KG_PATH", str(path))
    monkeypatch.setenv("NOVA_KG_INGEST_INTERVAL", "3600")
    store = KGStore(path)
    store.init_schema()
    store.close()
    script = tmp_path / "worker.py"
    script.write_text(
        "import os, signal\n"
        "from novafabric.kg import worker\n"
        "real = worker.ingest_capsule_dir\n"
        "def ingest(pipeline, target, **kwargs):\n"
        "    if target.name.startswith('bad'):\n"
        "        os.kill(os.getpid(), signal.SIGKILL)\n"
        "    return real(pipeline, target, **kwargs)\n"
        "worker.ingest_capsule_dir = ingest\n"
        "worker.main()\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "novafabric.kg.isolated.WORKER_COMMAND", (sys.executable, "-P", str(script))
    )
    return path


@pytest.fixture
def serve(tmp_path: Path, kg: Path) -> Iterator[Callable[[], TestClient]]:
    opened: list[TestClient] = []

    def _start() -> TestClient:
        client = TestClient(
            create_app(token=TOKEN, capsule_dir=tmp_path / "runs", db_path=tmp_path / "r.db")
        )
        client.__enter__()
        opened.append(client)
        return client

    (tmp_path / "runs").mkdir()
    yield _start
    for client in opened:
        client.__exit__(None, None, None)


def _left_out(client: TestClient, route: str) -> list[str]:
    body = client.get(route, headers=AUTH).json()
    assert body["store_health"] == "ok", body
    assert body.get("left_out_count", 0) == len(body.get("left_out", []))
    return [entry["capsule"] for entry in body.get("left_out", [])]


def test_more_bad_capsules_than_the_limit_leave_the_graph_on(
    tmp_path: Path, serve: Callable[[], TestClient], caplog: pytest.LogCaptureFixture
) -> None:
    runs = tmp_path / "runs"
    client = serve()
    assert "left_out" not in client.get("/api/kg/status", headers=AUTH).json()
    bad = [f"bad-{n}" for n in range(CRASH_LOOP_LIMIT + 1)]
    for name in ("a-good", *bad, "c-good"):
        _capsule(runs, name)

    with caplog.at_level(logging.WARNING):
        body = client.post("/api/kg/ingest-all", headers=AUTH, json={}).json()

    assert body["ok"] is True, body
    assert (body["newly_ingested"], body["failed"], body["skipped"]) == (2, len(bad), 0)
    assert body["left_out_count"] == len(bad)
    for name in bad:
        named = [r for r in caplog.records if name in r.getMessage()]
        assert len(named) == 1 and "SIGKILL" in named[0].getMessage(), name
        assert "nova kg ingest" in named[0].getMessage()
    for route in ("/api/kg/status", "/v1/kg/status"):
        assert _left_out(client, route) == bad

    # A restart neither forgets them nor tries them again.
    restarted = serve()
    caplog.clear()
    assert _left_out(restarted, "/api/kg/status") == bad
    again = restarted.post("/api/kg/ingest-all", headers=AUTH, json={}).json()
    assert (again["newly_ingested"], again["failed"], again["skipped"]) == (0, len(bad), 2)
    assert not [r for r in caplog.records if "SIGKILL" in r.getMessage()]
    _capsule(runs, "d-good")
    assert restarted.post("/api/kg/ingest-all", headers=AUTH, json={}).json()["newly_ingested"] == 1


def test_auto_ingest_leaves_it_out_once(
    tmp_path: Path,
    serve: Callable[[], TestClient],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setenv("NOVA_KG_INGEST_INTERVAL", "0.05")
    client = serve()
    for name in ("bad-one", "good"):
        _capsule(tmp_path / "runs", name)
    deadline = time.monotonic() + 60
    while client.get("/api/kg/status", headers=AUTH).json().get("edge_count") != 1:
        assert time.monotonic() < deadline
        time.sleep(0.1)
    time.sleep(0.5)  # several more ticks
    assert _left_out(client, "/api/kg/status") == ["bad-one"]
    assert len([r for r in caplog.records if "SIGKILL" in r.getMessage()]) == 1


def test_one_capsule_by_hand_is_answered_and_can_be_tried_again(
    tmp_path: Path, serve: Callable[[], TestClient], kg: Path
) -> None:
    client = serve()
    bad = _capsule(tmp_path / "runs", "bad-one")

    def _ingest() -> dict[str, Any]:
        response = client.post("/api/kg/ingest", headers=AUTH, json={"capsule_path": str(bad)})
        assert response.status_code == 200, response.text
        body: dict[str, Any] = response.json()
        return body

    body = _ingest()
    assert body["ok"] is False and "SIGKILL" in body["error"], body
    assert str(tmp_path) not in body["error"]
    assert _left_out(client, "/api/kg/status") == ["bad-one"]

    shown = CliRunner().invoke(cli, ["kg", "status", "--path", str(kg)])
    assert shown.exit_code == 0, shown.output
    assert "left out" in shown.output and "bad-one" in shown.output

    # `nova kg ingest` has no worker to lose: it takes the capsule and ends the record.
    done = CliRunner().invoke(cli, ["kg", "ingest", str(bad), "--path", str(kg)])
    assert done.exit_code == 0, done.output
    assert _left_out(client, "/api/kg/status") == []
    after = client.post("/api/kg/ingest-all", headers=AUTH, json={}).json()
    assert (after["failed"], after["skipped"]) == (0, 1), after
