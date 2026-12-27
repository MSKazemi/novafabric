"""``nova serve`` parses a capsule manifest off the event loop.

PyYAML takes seconds for each MiB, so parsing on the loop stops every other request of
the server.
"""

from __future__ import annotations

import datetime
import json
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
import yaml

pytest.importorskip("fastapi")
pytest.importorskip("cryptography")

from _manifest_loop_watch import (  # noqa: E402
    LARGE,
    RUN_ID,
    around_parses,
    in_request_thread,
    manifest_text,
    on_event_loop,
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


def _seal(tmp_path: Path, capsule: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Seal *capsule* with a new local profile: only a sealed one is verified."""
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
        _seal(tmp_path, runs / RUN_ID, monkeypatch)
    parses = record_parses(monkeypatch)

    answer = client.get(url_of(route, RUN_ID), headers=HEADERS)

    assert answer.status_code == 200, answer.text
    assert parses and not any(parses)


def test_large_manifests_are_parsed_one_at_a_time(
    client: TestClient, runs: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A parsed manifest takes many times the memory of its text, so they must not add up.
    run_ids = [f"01KE000000000000000000001{n}" for n in range(3)]
    for run_id in run_ids:
        _write(runs, run_id, padding=LARGE)
    lock = threading.Lock()
    now = [0]
    most = [0]
    on_loop: list[bool] = []

    def slow(_stream: Any) -> None:
        on_loop.append(on_event_loop())
        if not in_request_thread():
            return  # the server's own refresh of its index is not a request
        with lock:
            now[0] += 1
            most[0] = max(most[0], now[0])
        time.sleep(0.2)
        with lock:
            now[0] -= 1

    around_parses(monkeypatch, slow)

    def diagnose(run_id: str) -> Any:
        return client.get(f"/api/runs/{run_id}/diagnose", headers=HEADERS)

    with ThreadPoolExecutor(3) as pool:
        answers = list(pool.map(diagnose, run_ids))

    assert [a.json()["ok"] for a in answers] == [True, True, True]
    assert not any(on_loop)
    assert most == [1]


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
