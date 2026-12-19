"""Distributed validation, Sigstore signing and the topology feed on a broken seal.

A read says so (``POST /api/runs/{run_id}/validate-distributed``,
``/topology/stream``, ``POST /api/topology/seed``). Signing refuses, as the
export routes do: it would publish a signature over a capsule its own seal
contradicts.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from _sealed_capsule import seal_home  # noqa: E402
from assurance_challenge import corpus  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve.app import create_app  # noqa: E402
from novafabric.trust.novaseal import sigstore_signer  # noqa: E402

TOKEN = "test-token-1234567890abcdef"
HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    seal_home(tmp_path / "home", monkeypatch)
    path = tmp_path / "capsules"
    path.mkdir()
    return path


@pytest.fixture
def client(tmp_path: Path, store: Path) -> TestClient:
    app = create_app(
        token=TOKEN, capsule_dir=store, db_path=tmp_path / "r.db", topology_enabled=True
    )
    return TestClient(app)


def _capsule(store: Path, run_id: str, *, sealed: bool = True) -> Path:
    capsule = store / run_id
    fields = corpus.manifest()
    fields.update(run_id=run_id, exit_code=0)
    node = {"run_id": run_id, "status": "COMPLETE", "children_expected": 0}
    content = {**corpus.files(), "capsule.json": json.dumps(node)}
    written = corpus.write(capsule, content, fields)
    if sealed:
        corpus.seal(capsule, written)
    return capsule


def _tamper(capsule: Path) -> None:
    (capsule / "outputs" / "stdout.txt").write_text("edited after sealing\n")


def _validate(client: TestClient, run_id: str) -> dict[str, Any]:
    response = client.post(f"/api/runs/{run_id}/validate-distributed", headers=HEADERS)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


# ---------- validate distributed ----------


@pytest.mark.parametrize("sealed", [True, False], ids=["sealed", "unsealed"])
def test_validation_says_nothing_about_a_seal_that_is_not_broken(
    client: TestClient, store: Path, sealed: bool
) -> None:
    _capsule(store, "run-ok", sealed=sealed)

    body = _validate(client, "run-ok")

    assert body["ok"] is True
    assert "seal_status" not in body and "seal_reason" not in body


def test_validation_of_a_parent_edited_after_sealing_says_so(
    client: TestClient, store: Path
) -> None:
    parent = _capsule(store, "run-bad")
    # The verdict is read from this file: edited after sealing, it still reads "COMPLETE".
    edited = {"run_id": "run-bad", "status": "COMPLETE", "children_expected": 0, "note": 1}
    (parent / "capsule.json").write_text(json.dumps(edited))

    body = _validate(client, "run-bad")

    assert body["status"] == "COMPLETE"  # the validator's own answer is unchanged
    assert body["seal_status"] == "digest_mismatch"
    assert body["seal_reason"] == "evidence_modified"


# ---------- sigstore sign ----------


class _FakeSigner:
    signed: list[bytes] = []

    def sign_artifact(self, data: bytes, *, interactive: bool = True) -> dict[str, Any]:
        _FakeSigner.signed.append(data)
        return {"fake": True}


@pytest.fixture
def signer(monkeypatch: pytest.MonkeyPatch) -> type[_FakeSigner]:
    monkeypatch.setattr(sigstore_signer, "SigstoreSigner", _FakeSigner)
    _FakeSigner.signed = []
    return _FakeSigner


def _sign(client: TestClient, run_id: str) -> Any:
    return client.post("/api/seal/sigstore/sign", headers=HEADERS, json={"capsule_id": run_id})


def test_signing_a_capsule_with_a_broken_seal_is_refused(
    client: TestClient, store: Path, signer: type[_FakeSigner], tmp_path: Path
) -> None:
    _tamper(_capsule(store, "run-bad"))

    response = _sign(client, "run-bad")

    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert "evidence_modified" in detail and "not signed" in detail
    assert str(store) not in detail
    assert signer.signed == []
    assert not list((tmp_path / "home").rglob("*.bundle.json"))


@pytest.mark.parametrize("sealed", [True, False], ids=["sealed", "unsealed"])
def test_signing_a_capsule_whose_seal_is_not_broken_goes_on(
    client: TestClient, store: Path, signer: type[_FakeSigner], sealed: bool
) -> None:
    capsule = _capsule(store, "run-ok", sealed=sealed)

    response = _sign(client, "run-ok")

    assert response.status_code == 200, response.text
    payload = sigstore_signer.sigstore_signing_payload(capsule)
    assert payload is not None and signer.signed == [payload[1]]


# ---------- topology ----------


def _events_for(socket: Any, node_ids: set[str]) -> dict[str, dict[str, Any]]:
    """The ``add_node`` events of *node_ids*, read off the socket."""
    import pyarrow.ipc as pa_ipc

    found: dict[str, dict[str, Any]] = {}
    for _ in range(100):
        frame = pa_ipc.open_stream(socket.receive_bytes()).read_all()
        event = json.loads(frame.column("payload")[0].as_py())
        if event.get("type") == "add_node" and event["node_id"] in node_ids:
            found[event["node_id"]] = event
        if len(found) == len(node_ids):
            return found
    raise AssertionError(f"only {sorted(found)} arrived")


def test_the_topology_feed_flags_a_run_whose_seal_is_broken(
    client: TestClient, store: Path
) -> None:
    pytest.importorskip("pyarrow")
    _capsule(store, "run-ok")
    _tamper(_capsule(store, "run-bad"))

    with client.websocket_connect(
        "/topology/stream", headers=HEADERS, subprotocols=["nova-tdp-v1"]
    ) as socket:
        seeded = client.post("/api/topology/seed", headers=HEADERS)
        nodes = _events_for(socket, {"run:run-ok", "run:run-bad"})

    assert seeded.status_code == 200, seeded.text
    assert seeded.json()["seal_invalid_runs"] == ["run-bad"]
    assert nodes["run:run-bad"]["seal_invalid"] is True
    assert "seal_invalid" not in nodes["run:run-ok"]


def test_a_topology_seed_with_no_broken_seal_adds_no_field(
    client: TestClient, store: Path
) -> None:
    _capsule(store, "run-ok")

    body = client.post("/api/topology/seed", headers=HEADERS).json()

    assert body["ok"] is True
    assert "seal_invalid_runs" not in body and "seal_unchecked_count" not in body
