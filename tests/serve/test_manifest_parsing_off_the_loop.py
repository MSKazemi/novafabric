"""``nova serve`` parses a capsule manifest off the event loop.

PyYAML takes seconds for each MiB, so parsing on the loop stops every other request of
the server.
"""

from __future__ import annotations

import datetime
import gc
import json
import threading
import time
import weakref
from collections.abc import Awaitable, Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import anyio
import pytest
import yaml

pytest.importorskip("fastapi")
pytest.importorskip("cryptography")

from _manifest_loop_watch import (  # noqa: E402
    LARGE,
    RUN_ID,
    HeldParse,
    done_within,
    large_parses_at_once,
    manifest_text,
    record_parses,
    run_get_routes,
    url_of,
)
from cryptography import x509  # noqa: E402
from cryptography.hazmat.primitives import hashes, serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import ec  # noqa: E402
from cryptography.x509.oid import NameOID  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from novafabric.capture.finalize import seal_capsule  # noqa: E402
from novafabric.serve import app as serve_app  # noqa: E402
from novafabric.serve import off_loop, run_detail_read  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "test-token-1234567890abcdef"
HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}
CHILD_ID = "01KE0000000000000000000009"

ROUTES = [
    "/api/runs/{run_id}",
    "/api/runs/{run_id}/children",
    "/api/runs/{run_id}/diagnose",
    "/api/runs/{run_id}/forensics-timeline",
    "/api/runs/{run_id}/safety-case",
    "/api/runs/{run_id}/trust-radar",
    "/api/lineage/{run_id}/emit-openlineage",
]

#: GET routes of one run that still parse its manifest on the event loop. Take a route
#: off the list when it is fixed; never add a new one.
STILL_ON_THE_LOOP: set[str] = set()


def _write(runs: Path, run_id: str, *, padding: int = 0) -> Path:
    cdir = runs / run_id
    cdir.mkdir(parents=True)
    (cdir / "capsule.yaml").write_text(manifest_text(run_id, padding=padding))
    return cdir


@pytest.fixture
def runs(tmp_path: Path) -> Path:
    runs = tmp_path / "runs"
    runs.mkdir()
    _write(runs, RUN_ID)
    child = _write(runs, CHILD_ID)
    edge = {"parent_run_id": RUN_ID, "edge_type": "spawned"}
    (child / "lineage.jsonl").write_text(json.dumps(edge) + "\n")
    return runs


@pytest.fixture
def client(tmp_path: Path, runs: Path) -> Iterator[TestClient]:
    # A local server, the default of `nova serve`: it has no read limits, so a run's
    # detail is read whole.
    app = create_app(
        token=TOKEN,
        capsule_dir=runs,
        db_path=tmp_path / "r.db",
        static_dir=None,
        loopback_bind=True,
    )
    with TestClient(app) as c:
        yield c


def _seal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *capsules: Path) -> None:
    """Seal *capsules* with a new local profile: only a sealed one is verified."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "test")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    key_path, cert_path = tmp_path / "seal.key", tmp_path / "seal.crt"
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    config = tmp_path / "novaseal.yaml"
    config.write_text(
        f"profile: local\nkey_path: {key_path}\ncert_path: {cert_path}\n"
        f"tsa_url: \nmerkle_db: {tmp_path / 'merkle.db'}\n"
    )
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_SEAL_CONFIG", str(config))
    monkeypatch.delenv("NOVAFABRIC_SEAL_DB_PATH", raising=False)
    for capsule in capsules:
        manifest = yaml.safe_load((capsule / "capsule.yaml").read_text())
        assert seal_capsule(capsule, manifest) is None


@pytest.mark.parametrize("route", ROUTES, ids=lambda r: r.rsplit("/", 1)[1])
def test_the_manifest_is_parsed_off_the_event_loop(
    client: TestClient,
    runs: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    route: str,
) -> None:
    if route.endswith("trust-radar"):
        _seal(tmp_path, monkeypatch, runs / RUN_ID)
    parses = record_parses(monkeypatch)

    answer = client.get(url_of(route, RUN_ID), headers=HEADERS)

    assert answer.status_code == 200, answer.text
    assert parses and not any(parses)


def _large_ids(count: int) -> list[str]:
    return [f"01KE000000000000000000001{n}" for n in range(count)]


@pytest.mark.parametrize("route", ROUTES, ids=lambda r: r.rsplit("/", 1)[1])
def test_large_manifests_are_parsed_one_at_a_time(
    client: TestClient,
    runs: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    route: str,
) -> None:
    # A parsed manifest takes many times the memory of its text, so they must not add up.
    # Sealed, so that the reads that check the seal are counted too.
    run_ids = _large_ids(3)
    _seal(tmp_path, monkeypatch, *(_write(runs, r, padding=LARGE) for r in run_ids))
    most = large_parses_at_once(monkeypatch)

    with ThreadPoolExecutor(3) as pool:
        answers = list(
            pool.map(lambda r: client.get(url_of(route, r), headers=HEADERS), run_ids)
        )

    assert [a.status_code for a in answers] == [200, 200, 200]
    assert most == [1]


def test_large_children_of_small_runs_are_parsed_one_at_a_time(
    client: TestClient, runs: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    parents = [f"01KE000000000000000000002{n}" for n in range(3)]
    for parent, child in zip(parents, _large_ids(3), strict=True):
        _write(runs, parent)
        edge = {"parent_run_id": parent, "edge_type": "spawned"}
        (_write(runs, child, padding=LARGE) / "lineage.jsonl").write_text(
            json.dumps(edge) + "\n"
        )
    most = large_parses_at_once(monkeypatch)

    def children(run_id: str) -> Any:
        return client.get(f"/api/runs/{run_id}/children", headers=HEADERS)

    with ThreadPoolExecutor(3) as pool:
        answers = list(pool.map(children, parents))

    assert [a.json()["child_count"] for a in answers] == [1, 1, 1]
    assert most == [1]


def _get_as_a_server_would(
    client: TestClient,
    path: str,
    send: Callable[[Any], Awaitable[None]],
    *,
    then_gone: bool = False,
    query: str = "",
) -> None:
    """One GET handed to the app, for the clients that ``TestClient`` cannot play."""
    messages = [{"type": "http.request", "body": b"", "more_body": False}]
    if then_gone:
        messages.append({"type": "http.disconnect"})

    async def receive() -> Any:
        if messages:
            return messages.pop(0)
        await anyio.sleep_forever()

    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": query.encode(),
        "root_path": "",
        "headers": [(k.lower().encode(), v.encode()) for k, v in HEADERS.items()],
        "client": ("127.0.0.1", 50000),
        "server": ("127.0.0.1", 4321),
    }

    async def call() -> None:
        with anyio.fail_after(20):
            await client.app(scope, receive, send)

    assert client.portal is not None
    client.portal.call(call)


class _Records(list):  # type: ignore[type-arg]
    """A list that can be watched: a plain one takes no weak reference."""


@pytest.mark.parametrize("query", ["", "limit=5"], ids=["whole", "paged"])
def test_a_parsed_run_detail_is_not_kept_while_a_client_reads_it(
    client: TestClient, runs: Path, monkeypatch: pytest.MonkeyPatch, query: str
) -> None:
    run_id = _large_ids(1)[0]
    _write(runs, run_id, padding=LARGE)
    watched: list[weakref.ref[_Records]] = []
    real = serve_app.load_full_capsule

    def load(*args: Any, **kwargs: Any) -> dict[str, Any]:
        body = real(*args, **kwargs)
        records = _Records(body["trace"])
        body["trace"] = records
        watched.append(weakref.ref(records))
        return body

    monkeypatch.setattr(serve_app, "load_full_capsule", load)
    # A worker thread drops a job's function, arguments and result only when it next
    # runs, which may be after the response has started. Hold them to the end, so that
    # the detail may be in none of them.
    lingering: list[tuple[Any, ...]] = []
    real_in_thread = off_loop.in_thread

    async def in_thread(fn: Callable[..., Any], /, *args: Any, **kwargs: Any) -> Any:
        result = await real_in_thread(fn, *args, **kwargs)
        lingering.append((fn, args, kwargs, result))
        return result

    monkeypatch.setattr(off_loop, "in_thread", in_thread)
    status: list[int] = []
    kept: list[bool] = []
    sent = bytearray()

    async def send(message: Any) -> None:
        if message["type"] == "http.response.start":
            status.append(message["status"])
            gc.collect()
            kept.append(watched[0]() is not None)
        else:
            sent.extend(message.get("body", b""))

    _get_as_a_server_would(client, f"/api/runs/{run_id}", send, query=query)

    assert status == [200]
    assert json.loads(bytes(sent))["manifest"]["run_id"] == run_id
    assert kept == [False]


def test_a_run_read_that_waits_for_the_reader_holds_no_turn(
    client: TestClient, runs: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Paged and limit-checked reads share one reader thread; a turn held in its queue
    # would stop every other read of a large run for as long as the reader is busy.
    waiting_id, other_id = _large_ids(2)
    _write(runs, waiting_id, padding=LARGE)
    _write(runs, other_id, padding=LARGE)
    reading, released = threading.Event(), threading.Event()
    real = run_detail_read.RunRead.check_size

    def check_size(self: Any, cdir: Path) -> None:
        if not reading.is_set():
            reading.set()
            released.wait(40)
        real(self, cdir)

    monkeypatch.setattr(run_detail_read.RunRead, "check_size", check_size)

    def get(path: str) -> Any:
        return client.get(f"/api/runs/{path}", headers=HEADERS)

    with ThreadPoolExecutor(3) as pool:
        first = pool.submit(get, f"{RUN_ID}?limit=5")
        assert reading.wait(30)
        queued = pool.submit(get, f"{waiting_id}?limit=5")
        time.sleep(1)  # time for it to reach the reader's queue
        diagnosed = pool.submit(get, f"{other_id}/diagnose")
        try:
            answered = done_within([diagnosed], 1, 10)
        finally:
            released.set()

    assert [a.status_code for a in answered] == [200]
    assert [first.result().status_code, queued.result().status_code] == [200, 200]


def test_reads_beyond_the_waiting_limit_are_refused(
    client: TestClient, runs: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = _large_ids(1)[0]
    _write(runs, run_id, padding=LARGE)
    monkeypatch.setattr(off_loop, "MAX_WAITING", 2)
    held = HeldParse(monkeypatch)

    def diagnose() -> Any:
        return client.get(f"/api/runs/{run_id}/diagnose", headers=HEADERS)

    with ThreadPoolExecutor(5) as pool:
        first = pool.submit(diagnose)
        assert held.started.wait(30)
        others = [pool.submit(diagnose) for _ in range(4)]
        try:
            refused = done_within(others, 2)
        finally:
            held.release.set()
    answers = [f.result() for f in [first, *others]]

    assert [a.status_code for a in refused] == [503, 503]
    assert all(a.headers["retry-after"] for a in refused)
    assert sorted(a.status_code for a in answers) == [200, 200, 200, 503, 503]


def test_a_queued_read_of_a_client_that_has_gone_is_not_done(
    client: TestClient, runs: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id, waiting_id = _large_ids(2)
    _write(runs, run_id, padding=LARGE)
    _write(runs, waiting_id, padding=LARGE)
    held = HeldParse(monkeypatch)
    status: list[int] = []

    async def send(message: Any) -> None:
        if message["type"] == "http.response.start":
            status.append(message["status"])

    with ThreadPoolExecutor(1) as pool:
        first = pool.submit(
            client.get, f"/api/runs/{run_id}/diagnose", headers=HEADERS
        )
        assert held.started.wait(30)
        try:
            _get_as_a_server_would(
                client, f"/api/runs/{waiting_id}/diagnose", send, then_gone=True
            )
        finally:
            held.release.set()
    assert first.result().status_code == 200
    assert status == [499]
    assert [t for t in held.texts if waiting_id in t] == []
    # The turn the one that was given up never took, or gave back, is free.
    assert client.get(f"/api/runs/{waiting_id}/diagnose", headers=HEADERS).is_success


def test_no_other_get_route_of_a_run_parses_its_manifest_on_the_loop(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    parses = record_parses(monkeypatch)
    routes = run_get_routes(client.app)
    assert set(ROUTES) <= set(routes)

    on_loop = set()
    for path in routes:
        parses.clear()
        client.get(url_of(path, RUN_ID), headers=HEADERS)
        if any(parses):
            on_loop.add(path)

    assert on_loop == STILL_ON_THE_LOOP
