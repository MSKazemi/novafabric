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
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from _manifest_loop_watch import (  # noqa: E402
    LARGE,
    OTHER_RUN_ID,
    RUN_ID,
    HeldParse,
    around_parses,
    done_within,
    in_request_thread,
    large_parses_at_once,
    manifest_text,
    record_parses,
    run_get_routes,
    url_of,
)
from fastapi.testclient import TestClient  # noqa: E402

from novafabric.server.app import create_app  # noqa: E402
from novafabric.server.capsule_store import (  # noqa: E402
    CapsuleStoreBusyError,
    FilesystemCapsuleStore,
)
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
    most = large_parses_at_once(monkeypatch)

    with ThreadPoolExecutor(3) as pool:
        answers = list(pool.map(lambda r: client.get(f"/v0/capsules/{r}"), run_ids))

    assert [a.status_code for a in answers] == [200, 200, 200]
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


class _SlottedStore:
    """The filesystem store with the download limit of the S3 one."""

    def __init__(self, root: Path) -> None:
        self._inner = FilesystemCapsuleStore(root)
        self._slots = threading.BoundedSemaphore(16)

    def materialize(self, run_id: str) -> AbstractContextManager[Path]:
        if not self._slots.acquire(blocking=False):
            raise CapsuleStoreBusyError("every download slot is taken")
        return self._lend(self._inner.materialize(run_id))

    @contextmanager
    def _lend(self, lease: AbstractContextManager[Path]) -> Iterator[Path]:
        try:
            with lease as cdir:
                yield cdir
        finally:
            self._slots.release()

    def free(self) -> int:
        taken = 0
        while self._slots.acquire(blocking=False):
            taken += 1
        for _ in range(taken):
            self._slots.release()
        return taken


def test_reads_of_any_size_that_wait_leave_download_slots_free(
    client: TestClient, store: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(store, RUN_ID, padding=LARGE)
    _write(store, OTHER_RUN_ID)
    slotted = _SlottedStore(store)
    client.app.state.capsule_store = slotted  # type: ignore[attr-defined]
    release = threading.Event()
    parsing: list[None] = []

    def hold(_stream: Any) -> None:
        if in_request_thread():
            parsing.append(None)
            release.wait(40)

    around_parses(monkeypatch, hold)

    def read(run_id: str) -> Any:
        return client.get(f"/v0/capsules/{run_id}")

    with ThreadPoolExecutor(17) as pool:
        # One large read and four small ones take every turn there is.
        running = [pool.submit(read, r) for r in [RUN_ID, *[OTHER_RUN_ID] * 4]]
        deadline = time.monotonic() + 30
        while len(parsing) < 5 and time.monotonic() < deadline:
            time.sleep(0.05)
        waiting = [pool.submit(read, r) for r in [RUN_ID, OTHER_RUN_ID] * 6]
        try:
            refused = done_within(waiting, 4)
            free = slotted.free()
        finally:
            release.set()

    assert [a.status_code for a in refused] == [503] * 4
    assert free == 3
    assert [f.result().status_code for f in running] == [200] * 5


def test_large_reads_that_wait_leave_download_slots_free(
    client: TestClient, store: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(store, RUN_ID, padding=LARGE)
    _write(store, OTHER_RUN_ID)
    client.app.state.capsule_store = _SlottedStore(store)  # type: ignore[attr-defined]
    held = HeldParse(monkeypatch)

    def read() -> Any:
        return client.get(f"/v0/capsules/{RUN_ID}")

    with ThreadPoolExecutor(16) as pool:
        first = pool.submit(read)
        assert held.started.wait(30)
        others = [pool.submit(read) for _ in range(15)]
        try:
            refused = done_within(others, 7)
            small = client.get(f"/v0/capsules/{OTHER_RUN_ID}")
        finally:
            held.release.set()
    answers = [f.result() for f in [first, *others]]

    assert small.status_code == 200, small.text
    assert [a.status_code for a in refused] == [503] * 7
    assert all(a.headers["retry-after"] for a in refused)
    assert sorted(a.status_code for a in answers) == [200] * 9 + [503] * 7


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
