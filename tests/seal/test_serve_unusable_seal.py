"""The verify routes of ``nova serve`` never answer "absent" for a seal they cannot read."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from _sealed_capsule import UNUSABLE_SEALS, seal_home, sealed_capsule, unusable_seal
from assurance_challenge import corpus
from fastapi.testclient import TestClient

from novafabric.evidence.bundle import EvidenceBundleBuilder
from novafabric.evidence.signing import LocalSigner, generate_keypair
from novafabric.serve.app import create_app

RUN = str(corpus.manifest()["run_id"])
TOKEN = "unusable-seal-token"
HEADERS = {"host": "127.0.0.1:4321", "authorization": f"Bearer {TOKEN}"}
LINKS = ("link", "dangling-link")


@pytest.fixture
def capsule(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    seal_home(tmp_path / "home", monkeypatch)
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    return sealed_capsule(tmp_path / "runs" / RUN)


@pytest.fixture
def client(capsule: Path, tmp_path: Path) -> Iterator[TestClient]:
    api = create_app(token=TOKEN, capsule_dir=capsule.parent, db_path=tmp_path / "registry.db")
    with TestClient(api, raise_server_exceptions=False) as made:
        yield made


@pytest.mark.parametrize("kind", ["file", "no-access", "list-only", "envelope-no-access"])
def test_a_missing_manifest_beside_an_unusable_seal_is_a_failed_check(
    client: TestClient, capsule: Path, kind: str
) -> None:
    (capsule / "capsule.yaml").unlink()
    with unusable_seal(capsule, kind):
        answer = client.post(f"/api/runs/{RUN}/verify", headers=HEADERS)
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert (body["sealed"], body["valid"]) == (True, False)
    assert any(UNUSABLE_SEALS[kind] in error for error in body["errors"]), body["errors"]


@pytest.mark.parametrize("kind", LINKS)
def test_a_link_at_the_seal_is_refused_by_name_not_unknown(
    client: TestClient, capsule: Path, kind: str
) -> None:
    (capsule / "capsule.yaml").unlink()
    with unusable_seal(capsule, kind):
        answer = client.post(f"/api/runs/{RUN}/verify", headers=HEADERS)
    assert answer.status_code == 403, answer.text
    assert ".seal" in answer.json()["detail"]


def test_a_directory_with_neither_manifest_nor_seal_is_still_unknown(
    client: TestClient, capsule: Path
) -> None:
    (capsule.parent / "nothing").mkdir()
    answer = client.post("/api/runs/nothing/verify", headers=HEADERS)
    assert answer.status_code == 404, answer.text


@pytest.fixture
def bundle(capsule: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    """The id of an Evidence Bundle of the sound capsule, whose signer is trusted."""
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    private, public = generate_keypair(tmp_path / "keys")
    EvidenceBundleBuilder(
        capsule, LocalSigner(private), evidence / "b1.zip", audit_log_path=tmp_path / "a.jsonl"
    ).build()
    monkeypatch.setenv("NOVAFABRIC_EVIDENCE_DIR", str(evidence))
    monkeypatch.setenv("NOVAFABRIC_EVIDENCE_TRUSTED_KEYS", str(public))
    return "b1"


def _bundle_verdict(client: TestClient, bundle: str) -> dict[str, Any]:
    answer = client.post(f"/api/evidence/{bundle}/verify", headers=HEADERS)
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert isinstance(body, dict)
    return body


@pytest.mark.parametrize("kind", ["file", "no-access", "log-entry-no-access"])
def test_the_bundle_route_fails_the_log_check_of_an_unusable_local_seal(
    bundle: str, client: TestClient, capsule: Path, kind: str
) -> None:
    """The bundle itself is sound: only the local capsule of its run lost its seal."""
    sound = _bundle_verdict(client, bundle)
    assert (sound["valid"], sound["log_integrity_ok"]) == (True, True), sound["errors"]
    with unusable_seal(capsule, kind):
        body = _bundle_verdict(client, bundle)
    assert body["log_integrity_ok"] is False
    assert body["valid"] is False
    assert any(UNUSABLE_SEALS[kind] in error for error in body["errors"]), body["errors"]


def test_the_bundle_route_has_nothing_to_check_without_a_local_seal(
    bundle: str, client: TestClient, capsule: Path, tmp_path: Path
) -> None:
    capsule.rename(tmp_path / "elsewhere")
    body = _bundle_verdict(client, bundle)
    assert body["log_integrity_ok"] is None
    assert body["valid"] is True, body["errors"]
