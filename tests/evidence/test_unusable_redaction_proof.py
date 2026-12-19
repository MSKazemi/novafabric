"""An export refuses a redaction proof it cannot attest, naming it, with no traceback."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric.adapters._capsule import begin_capture
from novafabric.cli.main import app
from novafabric.evidence.bundle import (
    CapsuleSetBundleBuilder,
    CapsuleValidationError,
    EvidenceBundleBuilder,
    UnusableProofError,
)
from novafabric.evidence.signing import LocalSigner, ensure_signing_key

pytest.importorskip("fastapi")

from server.test_evidence_failed_exports_leave_no_entry import _write_capsule  # noqa: E402

RUN = "01EVPR00000000000000000001"
OTHER = "01EVPR00000000000000000002"


def _good() -> dict[str, Any]:
    return {
        "proof_id": "01EVPR00000000000000000009",
        "chain_hash": "sha256:" + "a" * 64,
        "findings_count": {"total": 0},
        "scanner": {"name": "novafabric.secrets"},
        "unsafe_skips": [],
    }


def _without(key: str) -> str:
    return json.dumps({k: v for k, v in _good().items() if k != key})


def _with(key: str, value: Any) -> str:
    return json.dumps({**_good(), key: value})


UNUSABLE = {
    "empty-object": "{}",
    "empty-file": "",
    "truncated": '{"proof_id": ',
    "not-utf8": b"\xff\xfe\x00",
    "list": "[]",
    "null": "null",
    "too-deep": "[" * 200_000,
    "no-proof-id": _without("proof_id"),
    "no-chain-hash": _without("chain_hash"),
    "no-findings-count": _without("findings_count"),
    "no-scanner": _without("scanner"),
    "empty-chain-hash": _with("chain_hash", ""),
    "findings-count-empty": _with("findings_count", {}),
    "findings-count-int": _with("findings_count", 0),
    "total-text": _with("findings_count", {"total": "0"}),
    "scanner-text": _with("scanner", "novafabric.secrets"),
    "scanner-no-name": _with("scanner", {}),
    "skips-not-a-list": _with("unsafe_skips", 3),
}


def _capsule(parent: Path, proof: str | bytes, run_id: str = RUN) -> Path:
    cdir = _write_capsule(parent, run_id, unsafe_skips=[])
    data = proof.encode() if isinstance(proof, str) else proof
    (cdir / "redaction-proof.json").write_bytes(data)
    return cdir


@pytest.fixture()
def key(tmp_path: Path) -> Path:
    path = tmp_path / "key.pem"
    ensure_signing_key(path)
    return path


@pytest.mark.parametrize("proof", UNUSABLE.values(), ids=UNUSABLE.keys())
def test_the_builder_refuses_an_unusable_proof(
    tmp_path: Path, key: Path, proof: str | bytes
) -> None:
    cdir = _capsule(tmp_path, proof)
    out = tmp_path / "bundle.zip"
    builder = EvidenceBundleBuilder(capsule_dir=cdir, signer=LocalSigner(key), output_path=out)

    with pytest.raises(UnusableProofError, match="redaction-proof.json") as caught:
        builder.build()

    assert isinstance(caught.value, CapsuleValidationError)
    assert RUN in str(caught.value)
    assert not out.exists()


def test_allowing_unsafe_skips_does_not_accept_an_unusable_proof(
    tmp_path: Path, key: Path
) -> None:
    cdir = _capsule(tmp_path, "{}")
    builder = EvidenceBundleBuilder(
        capsule_dir=cdir,
        signer=LocalSigner(key),
        output_path=tmp_path / "bundle.zip",
        allow_unsafe_skips=True,
    )

    with pytest.raises(UnusableProofError):
        builder.build()


def test_a_capsule_set_names_the_member_with_the_unusable_proof(
    tmp_path: Path, key: Path
) -> None:
    good = _capsule(tmp_path, json.dumps(_good()))
    bad = _capsule(tmp_path, "{}", OTHER)
    out = tmp_path / "bundle.zip"
    builder = CapsuleSetBundleBuilder(
        capsule_dirs=[good, bad], signer=LocalSigner(key), output_path=out
    )

    with pytest.raises(UnusableProofError, match=OTHER):
        builder.build()

    assert not out.exists()


def test_the_smallest_usable_proof_still_exports(tmp_path: Path, key: Path) -> None:
    cdir = _capsule(tmp_path, json.dumps(_good()))
    out = tmp_path / "bundle.zip"

    EvidenceBundleBuilder(capsule_dir=cdir, signer=LocalSigner(key), output_path=out).build()

    assert out.exists()


@pytest.mark.parametrize("rescanned", [False, True], ids=["as-captured", "after-nova-redact"])
def test_a_real_proof_with_nothing_redacted_still_exports(
    tmp_path: Path, key: Path, monkeypatch: pytest.MonkeyPatch, rescanned: bool
) -> None:
    """Zero redactions is not an empty proof: the shape the product itself writes."""
    monkeypatch.delenv("NOVAFABRIC_SEAL_CONFIG", raising=False)
    capture = begin_capture(framework="testfw", run_name="clean", data_dir=tmp_path / "runs")
    capture.finish()
    cdir = capture.cap_dir
    if rescanned:
        result = CliRunner().invoke(app, ["redact", str(cdir)])
        assert result.exit_code == 0, result.output
    assert json.loads((cdir / "redaction-proof.json").read_text())["findings_count"]["total"] == 0
    out = tmp_path / "bundle.zip"

    EvidenceBundleBuilder(capsule_dir=cdir, signer=LocalSigner(key), output_path=out).build()

    assert out.exists()


@pytest.mark.parametrize("proof", ["{}", "[]", ""], ids=["empty-object", "list", "empty-file"])
def test_export_evidence_exits_2_and_names_the_proof(
    tmp_path: Path, key: Path, proof: str
) -> None:
    cdir = _capsule(tmp_path, proof)
    out = tmp_path / "bundle.zip"

    result = CliRunner().invoke(
        app, ["export-evidence", str(cdir), "--key", str(key), "--output", str(out)]
    )

    assert result.exit_code == 2, result.output
    assert "redaction-proof.json" in result.output
    assert isinstance(result.exception, SystemExit)
    assert not out.exists()


TOKEN = "unusable-proof-token-0123456789"
HEADERS = {"host": "127.0.0.1:4321", "authorization": f"Bearer {TOKEN}"}


@pytest.fixture()
def serve_stack(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    from fastapi.testclient import TestClient

    from novafabric.serve.app import create_app

    home = tmp_path / "home"
    (home / ".novafabric").mkdir(parents=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home / ".novafabric"))
    for name, leaf in (
        ("NOVAFABRIC_DASHBOARD_AUDIT_FILE", "dashboard-audit.jsonl"),
        ("NOVAFABRIC_AUDIT_LOG_PATH", "chained-audit.jsonl"),
        ("NOVAFABRIC_EVIDENCE_DIR", "evidence"),
    ):
        monkeypatch.setenv(name, str(home / leaf))
    store = tmp_path / "runs"
    store.mkdir()
    _capsule(store, "{}")
    app = create_app(token=TOKEN, capsule_dir=store, static_mounted_by_caller=True)
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client, home


def test_serve_export_answers_422(serve_stack: Any) -> None:
    client, home = serve_stack

    resp = client.post(f"/api/evidence/{RUN}", headers=HEADERS, json={"confirmed": True})

    assert resp.status_code == 422, resp.text
    assert "not exported" in resp.json()["detail"]
    assert str(home.parent) not in resp.text


def test_serve_cart_export_answers_422(serve_stack: Any) -> None:
    client, home = serve_stack
    item = {
        "kind": "run",
        "ref": RUN,
        "added_at": "2026-10-02T10:00:00Z",
        "added_by": "alice@example.org",
        "added_from": "?tab=runs",
    }

    resp = client.post(
        "/api/evidence/cart/export",
        headers=HEADERS,
        json={"items": [item], "confirmed": True},
    )

    assert resp.status_code == 422, resp.text
    assert "nothing was exported" in resp.json()["detail"]
    assert str(home.parent) not in resp.text


def test_server_export_answers_422(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi.testclient import TestClient

    from novafabric.server import deps
    from novafabric.server.app import create_app
    from novafabric.server.config import ServerConfig

    monkeypatch.setenv("NOVAFABRIC_EVIDENCE_DIR", str(tmp_path / "evidence"))
    store = tmp_path / "runs"
    store.mkdir()
    _capsule(store, "{}")
    cfg = ServerConfig(db_path=str(tmp_path / "server.db"), insecure_no_auth=True)
    server = create_app(cfg)
    server.dependency_overrides[deps.get_capsule_dir] = lambda: store

    resp = TestClient(server, raise_server_exceptions=False).post(
        "/v0/evidence", json={"run_id": RUN}
    )

    assert resp.status_code == 422, resp.text
    assert str(tmp_path) not in resp.text
