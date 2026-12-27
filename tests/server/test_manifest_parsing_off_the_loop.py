"""``nova server`` parses a capsule manifest off the event loop.

PyYAML takes seconds for each MiB, so parsing on the loop stops every other request of
the server.
"""

from __future__ import annotations

import io
import threading
import time
import zipfile
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from _manifest_loop_watch import (  # noqa: E402
    LARGE,
    OTHER_RUN_ID,
    RUN_ID,
    around_parses,
    manifest_text,
    on_event_loop,
    record_parses,
    run_get_routes,
    url_of,
)
from fastapi.testclient import TestClient  # noqa: E402

from novafabric.server.app import create_app  # noqa: E402
from novafabric.server.config import ServerConfig  # noqa: E402

#: GET routes of one run that still parse its manifest on the event loop. Take a route
#: off the list when it is fixed; never add a new one.
STILL_ON_THE_LOOP: set[str] = set()


def _write(store: Path, run_id: str, *, padding: int = 0) -> None:
    (store / run_id).mkdir(parents=True)
    (store / run_id / "capsule.yaml").write_text(manifest_text(run_id, padding=padding))


@pytest.fixture
def store(tmp_path: Path) -> Path:
    store = tmp_path / "capsules"
    store.mkdir()
    return store


@pytest.fixture
def client(
    tmp_path: Path, store: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[TestClient]:
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(store))
    config = ServerConfig(db_path=str(tmp_path / "server.db"), insecure_no_auth=True)
    with TestClient(create_app(config)) as c:
        yield c


def test_a_capsule_is_read_off_the_event_loop(
    client: TestClient, store: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(store, RUN_ID)
    parses = record_parses(monkeypatch)

    answer = client.get(f"/v0/capsules/{RUN_ID}")

    assert answer.status_code == 200, answer.text
    assert answer.json()["run_id"] == RUN_ID
    assert parses and not any(parses)


def test_an_uploaded_manifest_is_parsed_off_the_event_loop(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("capsule.yaml", manifest_text(RUN_ID))
    parses = record_parses(monkeypatch)

    answer = client.post("/v0/capsules", files={"capsule": ("c.zip", archive.getvalue())})

    assert answer.status_code == 201, answer.text
    assert parses and not any(parses)


def test_large_manifests_are_parsed_one_at_a_time(
    client: TestClient, store: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A parsed manifest takes many times the memory of its text, so they must not add up.
    run_ids = [f"01KE000000000000000000001{n}" for n in range(3)]
    for run_id in run_ids:
        _write(store, run_id, padding=LARGE)
    lock = threading.Lock()
    now = [0]
    most = [0]
    on_loop: list[bool] = []

    def slow(_stream: Any) -> None:
        on_loop.append(on_event_loop())
        with lock:
            now[0] += 1
            most[0] = max(most[0], now[0])
        time.sleep(0.2)
        with lock:
            now[0] -= 1

    around_parses(monkeypatch, slow)

    with ThreadPoolExecutor(3) as pool:
        answers = list(pool.map(lambda r: client.get(f"/v0/capsules/{r}"), run_ids))

    assert [a.status_code for a in answers] == [200, 200, 200]
    assert not any(on_loop)
    assert most == [1]


def test_a_small_capsule_is_answered_while_a_large_one_is_parsed(
    client: TestClient, store: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(store, RUN_ID, padding=LARGE)
    _write(store, OTHER_RUN_ID)
    parsing, answered = threading.Event(), threading.Event()
    gave_up: list[bool] = []

    def held(stream: Any) -> None:
        if len(stream) > LARGE:
            parsing.set()
            gave_up.append(not answered.wait(20))

    around_parses(monkeypatch, held)

    with ThreadPoolExecutor(1) as pool:
        large = pool.submit(client.get, f"/v0/capsules/{RUN_ID}")
        assert parsing.wait(30)
        try:
            small = client.get(f"/v0/capsules/{OTHER_RUN_ID}")
        finally:
            answered.set()

    assert small.status_code == 200, small.text
    assert large.result().status_code == 200
    assert gave_up and not any(gave_up)


def test_no_get_route_of_a_run_parses_its_manifest_on_the_loop(
    client: TestClient, store: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(store, RUN_ID)
    parses = record_parses(monkeypatch)
    routes = run_get_routes(client.app)
    assert "/v0/capsules/{run_id}" in routes

    on_loop = set()
    for path in routes:
        parses.clear()
        client.get(url_of(path, RUN_ID))
        if any(parses):
            on_loop.add(path)

    assert on_loop == STILL_ON_THE_LOOP
