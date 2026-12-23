"""The temporary Kùzu graphs of POST /api/kg/attack-path and /api/kg/blast-radius.

Kùzu is a native library, so the server never opens them: each is built and queried
in a knowledge-graph worker process. A job that fails or crashes is answered with a
stated error, never with a result that reads as "no path".
"""
from __future__ import annotations

import json
import sys
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from novafabric.serve.app import create_app

kuzu = pytest.importorskip("kuzu")

TOKEN = "test-token-kg-temp-graphs"
H = {"host": "127.0.0.1:4321"}
AUTH = {**H, "Authorization": f"Bearer {TOKEN}"}

ROUTES = [
    ("/api/kg/attack-path", {"from_entity": "run:a", "to_entity": "tool:b"}),
    ("/api/kg/blast-radius", {"entity": "run:a"}),
]
#: Keys that only a finished query may answer with.
RESULT_KEYS = {"path_found", "hops", "count", "entities"}


@pytest.fixture()
def capsule(tmp_path: Path) -> Path:
    cap = tmp_path / "runs" / "run-x"
    cap.mkdir(parents=True)
    edge = {
        "edge_type": "executes",
        "source": {"kind": "run", "ref": "a"},
        "target": {"kind": "tool", "ref": "b"},
        "created_at": "2026-07-02T14:00:00.000000Z",
        "capsule_run_id": "run-x",
    }
    (cap / "lineage.jsonl").write_text(json.dumps(edge) + "\n", encoding="utf-8")
    return cap


@pytest.fixture()
def app(capsule: Path, tmp_path: Path) -> FastAPI:
    return create_app(
        capsule_dir=capsule.parent,
        token=TOKEN,
        db_path=tmp_path / "registry.db",
        static_dir=None,
    )


@pytest.fixture()
def client(app: FastAPI) -> Iterator[TestClient]:
    # Entered, so that every request shares one event loop, as under uvicorn.
    with TestClient(app) as entered:
        yield entered


def _fake_worker(app: FastAPI, tmp_path: Path, body: str) -> None:
    """Replace the graph-query worker with a script that runs *body*."""
    script = tmp_path / "fake_worker.py"
    script.write_text(
        "import json, os, signal, sys, time\n"
        "from pathlib import Path\n"
        "request = json.loads(sys.stdin.readline())\n" + body,
        encoding="utf-8",
    )
    app.state.spkg_worker._command = (sys.executable, "-I", str(script))


def _post(client: TestClient, capsule: Path, route: str, body: dict[str, Any]) -> Any:
    return client.post(route, json={"capsule_path": str(capsule), **body}, headers=AUTH)


@pytest.mark.parametrize(("route", "body"), ROUTES)
def test_the_server_process_never_opens_a_temporary_graph(
    route: str,
    body: dict[str, str],
    client: TestClient,
    capsule: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def forbidden(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("the server process opened a Kùzu database")

    monkeypatch.setattr(kuzu, "Database", forbidden)
    r = _post(client, capsule, route, body)
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is True
    assert r.json().get("hops", r.json().get("count")) == 1


@pytest.mark.parametrize(("route", "body"), ROUTES)
@pytest.mark.parametrize(
    ("death", "stated"),
    [
        ("os.kill(os.getpid(), signal.SIGSEGV)\n", "SIGSEGV"),
        ("sys.exit(0)\n", "status 0"),
    ],
)
def test_a_crashed_graph_job_is_a_stated_error_and_blocks_nothing_else(
    route: str,
    body: dict[str, str],
    death: str,
    stated: str,
    app: FastAPI,
    client: TestClient,
    capsule: Path,
    tmp_path: Path,
) -> None:
    seen = tmp_path / "seen"
    _fake_worker(app, tmp_path, f"open({str(seen)!r}, 'a').write(request['path'] + '\\n')\n" + death)
    # Twice: each request has its own graph, so one crash does not refuse the next.
    for _ in range(2):
        r = _post(client, capsule, route, body)
        assert r.status_code == 503, r.text
        assert stated in r.json()["detail"]
        assert "no result" in r.json()["detail"]
        assert not RESULT_KEYS & r.json().keys()
    paths = [Path(line) for line in seen.read_text().splitlines()]
    assert len(set(paths)) == 2  # no database file is ever opened twice
    assert not any(path.parent.exists() for path in paths)  # removed after a crash too
    assert app.state.kg_worker.disabled_reason is None  # the persistent graph is unaffected
    assert client.get("/api/health", headers=AUTH).status_code == 200


@pytest.mark.parametrize(("route", "body"), ROUTES)
def test_a_graph_job_that_raises_is_a_stated_error(
    route: str,
    body: dict[str, str],
    app: FastAPI,
    client: TestClient,
    capsule: Path,
    tmp_path: Path,
) -> None:
    reply = {"type": "error", "kind": "op", "message": "Binder exception"}
    _fake_worker(app, tmp_path, f"print({json.dumps(reply)!r}, flush=True)\n")
    r = _post(client, capsule, route, body)
    assert r.status_code == 500, r.text
    assert "graph query failed" in r.json()["detail"]
    assert not RESULT_KEYS & r.json().keys()


@pytest.mark.parametrize(("route", "body"), ROUTES)
def test_a_worker_without_kuzu_says_so(
    route: str,
    body: dict[str, str],
    app: FastAPI,
    client: TestClient,
    capsule: Path,
    tmp_path: Path,
) -> None:
    reply = {"type": "error", "kind": "import", "message": "kuzu not installed"}
    _fake_worker(app, tmp_path, f"print({json.dumps(reply)!r}, flush=True)\n")
    r = _post(client, capsule, route, body)
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is False
    assert "novafabric[spkg]" in r.json()["note"]
    assert not RESULT_KEYS & r.json().keys()


@pytest.mark.parametrize(("route", "body"), ROUTES)
def test_health_answers_while_a_temporary_graph_is_built(
    route: str,
    body: dict[str, str],
    app: FastAPI,
    client: TestClient,
    capsule: Path,
    tmp_path: Path,
) -> None:
    started, release = tmp_path / "started", tmp_path / "release"
    _fake_worker(
        app,
        tmp_path,
        f"Path({str(started)!r}).touch()\n"
        "deadline = time.monotonic() + 20\n"
        f"while not Path({str(release)!r}).exists():\n"
        "    if time.monotonic() > deadline:\n"
        "        sys.exit(1)\n"
        "    time.sleep(0.01)\n"
        "value = 1 if request['op'] == 'attack_path' else []\n"
        "print(json.dumps({'type': 'result', 'value': value}), flush=True)\n",
    )
    with ThreadPoolExecutor(max_workers=1) as pool:
        graph = pool.submit(_post, client, capsule, route, body)
        deadline = time.monotonic() + 20
        while not started.exists():
            assert time.monotonic() < deadline, "the worker never started"
            time.sleep(0.01)
        assert client.get("/api/health", headers=AUTH).status_code == 200
        release.touch()
        assert graph.result(timeout=30).json()["ok"] is True


def test_temporary_graphs_are_built_one_at_a_time(
    app: FastAPI, client: TestClient, capsule: Path, tmp_path: Path
) -> None:
    # Each open Kùzu database reserves terabytes of address space and each worker is
    # a process, so requests must not start as many as there are of them.
    log = tmp_path / "log"
    _fake_worker(
        app,
        tmp_path,
        f"open({str(log)!r}, 'a').write('(')\n"
        "time.sleep(0.5)\n"
        f"open({str(log)!r}, 'a').write(')')\n"
        "value = 1 if request['op'] == 'attack_path' else []\n"
        "print(json.dumps({'type': 'result', 'value': value}), flush=True)\n",
    )
    with ThreadPoolExecutor(max_workers=2) as pool:
        answers = [pool.submit(_post, client, capsule, route, body) for route, body in ROUTES]
        assert all(a.result(timeout=30).json()["ok"] is True for a in answers)
    assert log.read_text() == "()()"
