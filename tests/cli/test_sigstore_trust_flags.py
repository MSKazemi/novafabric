"""A Sigstore answer says what the capsule's own checks say, not only the signature."""

from __future__ import annotations

import sys
import types
from pathlib import Path
from typing import Any

import pytest
from _flagged_capsule import INCOMPLETE, TAMPERED, flagged_capsule
from _sealed_capsule import seal_home
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.serve.app import create_app
from novafabric.trust.novaseal import sigstore_signer
from novafabric.trust.novaseal.sigstore_signer import SigstoreVerificationResult

TOKEN = "sigstore-flags-token"
HEADERS = {"host": "127.0.0.1:4321", "authorization": f"Bearer {TOKEN}"}
BUNDLE = {"mediaType": "application/vnd.dev.sigstore.bundle+json;version=0.3"}

CASES = [
    # metadata, sealed, edit after sealing, seal_check, passes, words said
    ({}, True, False, "verified", True, "Capsule seal: verified"),
    ({}, False, False, "absent", True, "Capsule seal: not checked"),
    (INCOMPLETE, False, False, "absent", False, "capture_incomplete"),
    (TAMPERED, False, False, "absent", False, "capture_tampered"),
    ({}, True, True, "invalid", False, "evidence_modified"),
]


@pytest.fixture(autouse=True)
def _faked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A signature that verifies, so only the capsule's flags decide."""
    seal_home(tmp_path / "home", monkeypatch)
    # `nova verify` only checks that the extra imports; the signer is faked.
    monkeypatch.setitem(sys.modules, "sigstore", types.ModuleType("sigstore"))
    good = SigstoreVerificationResult(
        valid=True, identity="ci@example.com", rekor_log_index=1, error=None
    )
    signer = sigstore_signer.SigstoreSigner
    monkeypatch.setattr(signer, "verify_bundle", lambda *a, **k: good)
    monkeypatch.setattr(signer, "sign_artifact", lambda *a, **k: BUNDLE)
    monkeypatch.setattr(sigstore_signer, "has_cached_trust_root", lambda: True)


def _capsule(store: Path, metadata: dict[str, str], sealed: bool, edit: bool) -> Path:
    store.mkdir(exist_ok=True)
    capsule = flagged_capsule(store / "cap", metadata, sealed=sealed)
    if edit:
        (capsule / "outputs" / "stdout.txt").write_text("edited after sealing\n")
    return capsule


@pytest.mark.parametrize(("metadata", "sealed", "edit", "check", "passes", "said"), CASES)
def test_nova_verify(
    tmp_path: Path,
    metadata: dict[str, str],
    sealed: bool,
    edit: bool,
    check: str,
    passes: bool,
    said: str,
) -> None:
    capsule = _capsule(tmp_path / "runs", metadata, sealed, edit)
    home = tmp_path / "bundles"
    sigstore_signer.SigstoreBundleStore.store_bundle("c1", BUNDLE, home)

    done = CliRunner().invoke(
        app,
        ["verify", str(capsule), "--backend", "sigstore", "--capsule-id", "c1",
         "--home", str(home)],
    )

    assert done.exit_code == (0 if passes else 1), done.output
    assert said in " ".join(done.output.split())


@pytest.mark.parametrize(("metadata", "sealed", "edit", "check", "passes", "said"), CASES)
def test_the_verify_route(
    tmp_path: Path,
    metadata: dict[str, str],
    sealed: bool,
    edit: bool,
    check: str,
    passes: bool,
    said: str,
) -> None:
    store = tmp_path / "runs"
    _capsule(store, metadata, sealed, edit)
    home = Path(str(tmp_path / "home"))
    sigstore_signer.SigstoreBundleStore.store_bundle("cap", BUNDLE, home)
    client = TestClient(create_app(token=TOKEN, capsule_dir=store, db_path=tmp_path / "r.db"))

    body: dict[str, Any] = client.post(
        "/api/seal/sigstore/verify", headers=HEADERS, json={"capsule_id": "cap"}
    ).json()

    assert body["signature_valid"] is True, body
    assert body["valid"] is passes
    assert body["seal_check"] == check
    assert body["capture_incomplete"] is (metadata == INCOMPLETE)
    assert body["capture_tampered"] == metadata.get("capture_tampered")
    assert (body["error"] is None) is passes


def test_signing_carries_the_flags(tmp_path: Path) -> None:
    store = tmp_path / "runs"
    capsule = _capsule(store, INCOMPLETE, sealed=False, edit=False)
    client = TestClient(create_app(token=TOKEN, capsule_dir=store, db_path=tmp_path / "r.db"))

    body = client.post(
        "/api/seal/sigstore/sign", headers=HEADERS, json={"capsule_id": "cap"}
    ).json()
    done = CliRunner().invoke(
        app,
        ["seal", "sign", str(capsule / "capsule.yaml"), "--backend", "sigstore",
         "--capsule-id", "c1", "--home", str(tmp_path / "bundles")],
    )

    assert body["capture_incomplete"] is True, body
    assert body["seal_check"] == "absent"
    assert done.exit_code == 0, done.output
    assert "capture_incomplete" in done.output
