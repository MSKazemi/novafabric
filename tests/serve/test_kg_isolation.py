"""The knowledge graph must not be able to take ``nova serve`` down.

Kuzu is a native library: a damaged store, or two ``Database`` objects on one file
in one process, ends the process with a segmentation fault that no ``except`` can
catch. So the server never opens the store itself. Every operation runs in a
short-lived child process, one at a time, which opens the store once and closes it
in order. A child that dies disables the knowledge graph with one message and the
server keeps serving.
"""
from __future__ import annotations

import json
import logging
import os
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

pytest.importorskip("fastapi")
pytest.importorskip("starlette")
pytest.importorskip("kuzu")

from fastapi.testclient import TestClient  # noqa: E402

import novafabric.kg.store  # noqa: E402
from novafabric.kg.store import KGStore  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "test-token-kg-isolation"
HOST = {"host": "127.0.0.1:4321"}
AUTH = {**HOST, "Authorization": f"Bearer {TOKEN}"}
PAUSED = "Knowledge graph paused"  # the first failures: tried again after a growing pause
DISABLED = "Knowledge graph disabled"  # five in a row: off until the server restarts


def _capsule(base: Path, run_id: str) -> Path:
    cdir = base / run_id
    cdir.mkdir(parents=True)
    (cdir / "capsule.yaml").write_text(yaml.dump({"run_id": run_id}), encoding="utf-8")
    event = {
        "event_type": "ModelCallCompleted",
        "agent_id": f"agent-{run_id.lower()}",
        "model_id": "gpt-4o",
        "capsule_id": run_id,
    }
    (cdir / "model-calls.jsonl").write_text(json.dumps(event) + "\n", encoding="utf-8")
    return cdir


@pytest.fixture()
def paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    runs = tmp_path / "runs"
    runs.mkdir()
    kg = tmp_path / "kg" / "nova_kg.kuzu"
    monkeypatch.setenv("NOVA_KG_PATH", str(kg))
    monkeypatch.setenv("NOVA_KG_INGEST_INTERVAL", "0.05")
    return runs, kg


def _app(runs: Path) -> Any:
    return create_app(
        capsule_dir=runs, token=TOKEN, db_path=runs.parent / "registry.db", static_dir=None
    )


@pytest.fixture()
def serve(paths: tuple[Path, Path]) -> Iterator[Callable[[], TestClient]]:
    opened: list[TestClient] = []

    def _start() -> TestClient:
        client = TestClient(_app(paths[0]))
        client.__enter__()
        opened.append(client)
        return client

    yield _start
    for client in opened:
        client.__exit__(None, None, None)


def _wait_until(condition: Callable[[], bool], timeout: float = 30.0) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "condition not reached in time"
        time.sleep(0.05)


def _init_store(kg: Path) -> None:
    store = KGStore(kg)
    store.init_schema()
    store.close()


def _fake_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: str
) -> Callable[[], int]:
    """Replace the worker process with *body*; return how often it was started."""
    spawned = tmp_path / "spawned"
    script = tmp_path / "fake_worker.py"
    script.write_text(
        "import os, signal, sys\n"
        f"open({str(spawned)!r}, 'a').write('x')\n"
        "sys.stdin.readline()\n" + body,
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "novafabric.kg.isolated.WORKER_COMMAND", (sys.executable, "-I", str(script))
    )
    return lambda: len(spawned.read_text()) if spawned.exists() else 0


SEGFAULT = "os.kill(os.getpid(), signal.SIGSEGV)\n"


def test_capsules_a_worker_left_out_to_free_its_memory_go_to_the_next_one(
    paths: tuple[Path, Path],
    serve: Callable[[], TestClient],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runs, _kg = paths
    monkeypatch.setenv("NOVA_KG_INGEST_INTERVAL", "3600")
    # A share of the limit that any worker is over: each ends after one capsule.
    monkeypatch.setattr("novafabric.kg.isolated.BATCH_SHARE", 400)
    client = serve()  # auto-ingest has nothing to do yet
    _wait_until(lambda: client.get("/api/kg/status", headers=AUTH).status_code == 200)
    for number in range(3):
        _capsule(runs, f"01RUNPARTIAL000000000000{number}")

    reply = client.post("/api/kg/ingest-all", headers=AUTH, json={}).json()

    assert (reply["ok"], reply["newly_ingested"], reply["failed"]) == (True, 3, 0), reply
    again = client.post("/api/kg/ingest-all", headers=AUTH, json={}).json()
    assert (again["newly_ingested"], again["skipped"]) == (0, 3)  # each one was tracked


def test_the_server_process_never_opens_the_store(
    paths: tuple[Path, Path],
    serve: Callable[[], TestClient],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runs, _kg = paths
    monkeypatch.setenv("NOVA_KG_INGEST_INTERVAL", "3600")
    cdir = _capsule(runs, "01RUNISOLATION0000000001")
    opened_in_server: list[Path] = []

    def _refuse(self: KGStore, db_path: Any, **_: Any) -> None:
        opened_in_server.append(Path(db_path))
        raise AssertionError("the server process opened the KG store")

    monkeypatch.setattr(novafabric.kg.store.KGStore, "__init__", _refuse)
    client = serve()

    assert client.post("/api/kg/init", headers=AUTH).json()["ok"] is True
    body = client.post("/api/kg/ingest", json={"capsule_path": str(cdir)}, headers=AUTH)
    assert body.json()["ingested"] == 1, body.text
    assert client.post("/api/kg/ingest-all", json={}, headers=AUTH).json()["ok"] is True
    assert client.get("/api/kg/status", headers=AUTH).json()["store_health"] == "ok"
    assert client.get("/v1/kg/status", headers=AUTH).json()["ok"] is True
    assert client.get("/v1/kg/audit", headers=AUTH).json()["ok"] is True
    agent = "agent-01runisolation0000000001"
    edges = client.get(f"/api/kg/agents/{agent}/edges", headers=AUTH).json()
    assert len(edges["models"]) == 1
    query = client.get("/v1/kg/query", params={"agent_id": agent}, headers=AUTH).json()
    assert len(query["models"]) == 1
    assert client.get("/api/kg/topology", headers=AUTH).json()["ok"] is True
    assert opened_in_server == []


def test_auto_ingest_over_several_ticks_with_requests_in_between(
    paths: tuple[Path, Path], serve: Callable[[], TestClient]
) -> None:
    runs, kg = paths
    _init_store(kg)
    client = serve()
    for tick in range(3):
        _capsule(runs, f"01RUNTICK00000000000000{tick:02d}")

        def _ingested(want: int = tick + 1) -> bool:
            status = client.get("/api/kg/status", headers=AUTH).json()
            return status.get("edge_count") == want

        _wait_until(_ingested)
    assert client.get("/livez", headers=HOST).status_code == 200


def test_ingest_worker_killed_by_a_signal_pauses_kg_once_and_keeps_serving(
    paths: tuple[Path, Path],
    serve: Callable[[], TestClient],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    runs, kg = paths
    kg.parent.mkdir(parents=True)
    kg.touch()
    _capsule(runs, "01RUNCRASH00000000000001")
    spawned = _fake_worker(tmp_path, monkeypatch, SEGFAULT)
    client = serve()

    def _messages() -> list[str]:
        return [r.getMessage() for r in caplog.records if PAUSED in r.getMessage()]

    _wait_until(lambda: bool(_messages()))
    time.sleep(0.3)  # several more ticks
    assert spawned() == 1, "a dead worker must not be restarted on every tick"
    (message,) = _messages()
    assert "SIGSEGV" in message
    assert "tried again" in message  # a pause, not a latch: the next try comes by itself
    assert "move" in message.lower() and str(kg) in message

    assert client.get("/livez", headers=HOST).status_code == 200
    for method, url in (
        ("get", "/api/kg/status"),
        ("get", "/api/kg/topology"),
        ("get", "/api/kg/agents/a/edges"),
        ("get", "/v1/kg/status"),
        ("get", "/v1/kg/query?agent_id=a"),
        ("get", "/v1/kg/audit"),
        ("post", "/api/kg/init"),
        ("post", "/api/kg/ingest-all"),
    ):
        response = client.request(method, url, headers=AUTH)
        assert response.status_code == 503, (url, response.text)
        detail = response.json()["detail"]
        assert detail.startswith("KG unavailable") and "SIGSEGV" in detail, url
    assert client.get("/livez", headers=HOST).status_code == 200
    assert spawned() == 1
    assert kg.exists(), "the store is left where it is for the user to move"


@pytest.mark.parametrize("url", ["/api/kg/status", "/api/kg/ingest"])
def test_a_request_whose_worker_dies_does_not_take_the_server_down(
    url: str,
    paths: tuple[Path, Path],
    serve: Callable[[], TestClient],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runs, kg = paths
    monkeypatch.setenv("NOVA_KG_INGEST_INTERVAL", "3600")
    cdir = _capsule(runs, "01RUNROUTE00000000000001")
    kg.parent.mkdir(parents=True)
    kg.touch()
    _fake_worker(tmp_path, monkeypatch, SEGFAULT)
    client = serve()

    if url.endswith("ingest"):
        response = client.post(url, json={"capsule_path": str(cdir)}, headers=AUTH)
    else:
        response = client.get(url, headers=AUTH)
    assert response.status_code == 503, response.text
    assert "SIGSEGV" in response.json()["detail"]
    assert client.get("/livez", headers=HOST).status_code == 200


def test_a_worker_that_cannot_be_started_answers_503(
    paths: tuple[Path, Path],
    serve: Callable[[], TestClient],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _runs, kg = paths
    monkeypatch.setenv("NOVA_KG_INGEST_INTERVAL", "3600")
    kg.parent.mkdir(parents=True)
    kg.touch()
    monkeypatch.setattr(
        "novafabric.kg.isolated.WORKER_COMMAND", (str(tmp_path / "no-such-interpreter"),)
    )
    client = serve()

    response = client.get("/api/kg/status", headers=AUTH)
    assert response.status_code == 503, response.text
    assert response.json()["detail"].startswith("KG unavailable")
    assert client.get("/livez", headers=HOST).status_code == 200


def test_server_shutdown_leaves_no_worker_behind(
    paths: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runs, kg = paths
    kg.parent.mkdir(parents=True)
    kg.touch()
    _capsule(runs, "01RUNHANG000000000000001")
    pid_file = tmp_path / "pid"
    # Ignores the request to stop, like a worker stuck in native code.
    _fake_worker(
        tmp_path,
        monkeypatch,
        f"open({str(pid_file)!r}, 'w').write(str(os.getpid()))\n"
        "import time\ntime.sleep(600)\n",
    )
    monkeypatch.setattr("novafabric.kg.isolated.STOP_GRACE_S", 0.5)

    started = time.monotonic()
    with TestClient(_app(runs)):
        _wait_until(lambda: pid_file.exists() and pid_file.read_text() != "")
    assert time.monotonic() - started < 60
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid_file.read_text()), 0)


def test_a_store_that_cannot_be_opened_is_reported_and_paused(
    paths: tuple[Path, Path],
    serve: Callable[[], TestClient],
    caplog: pytest.LogCaptureFixture,
) -> None:
    runs, kg = paths
    kg.parent.mkdir(parents=True)
    kg.write_bytes(b"this is not a kuzu database" * 512)
    _capsule(runs, "01RUNGARBAGE000000000001")
    client = serve()

    _wait_until(lambda: any(PAUSED in r.getMessage() for r in caplog.records))
    status = client.get("/api/kg/status", headers=AUTH)
    assert status.status_code == 503
    assert "could not be opened" in status.json()["detail"]
    assert client.get("/livez", headers=HOST).status_code == 200
    assert len([r for r in caplog.records if PAUSED in r.getMessage()]) == 1
    assert kg.read_bytes().startswith(b"this is not a kuzu database")


def test_a_store_locked_by_another_process_is_not_disabled(
    paths: tuple[Path, Path],
    serve: Callable[[], TestClient],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _runs, kg = paths
    monkeypatch.setenv("NOVA_KG_INGEST_INTERVAL", "3600")
    holder = KGStore(kg)
    holder.init_schema()
    client = serve()

    busy = client.get("/api/kg/status", headers=AUTH)
    assert busy.status_code == 503
    assert "another process" in busy.json()["detail"]
    holder.close()
    assert client.get("/api/kg/status", headers=AUTH).json()["store_health"] == "ok"
    assert not [
        r for r in caplog.records if PAUSED in r.getMessage() or DISABLED in r.getMessage()
    ]


def test_worker_log_records_reach_the_server_log(
    paths: tuple[Path, Path],
    serve: Callable[[], TestClient],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setenv("NOVA_KG_INGEST_INTERVAL", "3600")
    caplog.set_level(logging.INFO)
    assert serve().post("/api/kg/init", headers=AUTH).json()["ok"] is True
    assert any("KG schema initialised" in r.getMessage() for r in caplog.records)


def test_a_crash_while_closing_pauses_the_graph_and_the_server_recovers_by_itself(
    paths: tuple[Path, Path],
    serve: Callable[[], TestClient],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runs, kg = paths
    monkeypatch.setenv("NOVA_KG_INGEST_INTERVAL", "3600")
    kg.parent.mkdir(parents=True)
    kg.touch()
    monkeypatch.setattr("novafabric.kg.isolated.CLOSE_CRASH_RETRY_S", 0.5)
    spawned_file = tmp_path / "spawned"
    spawned = _fake_worker(
        tmp_path,
        monkeypatch,
        f"first = len(open({str(spawned_file)!r}).read()) == 1\n"
        "if first:\n"
        "    print('{\"type\": \"closing\"}', flush=True)\n"
        "    os.kill(os.getpid(), signal.SIGSEGV)\n"
        "print('{\"type\": \"result\", \"value\": null}', flush=True)\n",
    )
    client = serve()

    first = client.post("/api/kg/init", headers=AUTH)
    assert first.status_code == 503, first.text
    detail = first.json()["detail"]
    assert "while closing the store" in detail and "tried again" in detail
    assert client.get("/livez", headers=HOST).status_code == 200

    deadline = time.monotonic() + 30
    while True:
        again = client.post("/api/kg/init", headers=AUTH)
        if again.status_code != 503:
            break
        assert time.monotonic() < deadline, again.text
        time.sleep(0.1)
    assert again.status_code == 200, again.text
    assert spawned() == 2
