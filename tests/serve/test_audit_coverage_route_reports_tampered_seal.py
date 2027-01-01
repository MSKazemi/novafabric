"""The HTTP audit coverage route does not pass a capsule the CLI gate fails.

``nova audit coverage`` exits 1 when a scanned capsule carries a ``.seal`` that fails
verification (a ``seal_invalid`` finding). ``GET /api/compliance/audit/coverage`` built its
dict by hand and dropped the finding, so a tampered capsule answered ``threshold_met: true``
with nothing to say otherwise. It now carries ``findings`` and ``gate_passed`` (the CLI's
exit decision: score at or above the threshold AND no finding); the existing keys keep their
meaning. ``POST /api/compliance/audit/report`` spreads the whole report, findings included, and
its ``gate_passed`` is the exit decision of ``nova audit map``: no control is ``missing`` and no
finding blocks. It has no threshold.

A valid seal means the bytes it names are unchanged since sealing; it does not say who
signed them.
"""
from __future__ import annotations

import datetime
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from fastapi.testclient import TestClient

from novafabric.capture.finalize import evidence_digests
from novafabric.compliance.audit.models import AuditFinding, AuditReport
from novafabric.serve.app import create_app
from novafabric.trust.novaseal import KeyConfig, NovaSeal

TOKEN = "audit-coverage-token"
HOST = {"host": "127.0.0.1:4321"}
KINDS = ["valid", "absent", "tampered_member", "tampered_manifest", "corrupt_envelope",
         "seal_symlink", "seal_regular_file"]
INVALID_KINDS = [k for k in KINDS if k not in ("valid", "absent")]


@pytest.fixture()
def stack(tmp_path: Path) -> tuple[TestClient, Path]:
    store = tmp_path / "runs"
    store.mkdir()
    app = create_app(token=TOKEN, capsule_dir=store, db_path=tmp_path / "registry.db")
    return TestClient(app), store


def _seal_key(work: Path) -> tuple[Path, Path]:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "coverage-test")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder().subject_name(name).issuer_name(name)
        .public_key(key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=1))
        .not_valid_after(now + datetime.timedelta(days=1)).sign(key, hashes.SHA256())
    )
    key_path, cert_path = work / "seal.key", work / "seal.crt"
    key_path.write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ))
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return key_path, cert_path


def _make(store: Path, kind: str, work: Path, name: str = "cap") -> Path:
    capsule = store / name
    capsule.mkdir()
    (capsule / "model-calls.jsonl").write_text('{"model":"m"}\n')
    (capsule / "capsule.yaml").write_text(yaml.safe_dump({"run_id": name, "status": "success"}))
    if kind == "absent":
        return capsule
    work.mkdir(parents=True, exist_ok=True)
    key_path, cert_path = _seal_key(work)
    manifest = yaml.safe_load((capsule / "capsule.yaml").read_text())
    manifest["evidence_digests"] = evidence_digests(capsule)
    (capsule / "capsule.yaml").write_text(yaml.safe_dump(manifest))
    bundle = NovaSeal(
        config=KeyConfig(profile="local", key_path=str(key_path), cert_path=str(cert_path)),
        tsa_url="", db_path=str(work / "merkle.db"),
    ).seal(manifest)
    seal = capsule / ".seal"
    seal.mkdir()
    (seal / "manifest.dsse").write_bytes(bundle.dsse_envelope)
    (seal / "manifest.dsse.tsr").write_bytes(bundle.tsr)
    (seal / "log-entry.json").write_text(json.dumps(bundle.log_entry))
    if kind == "tampered_member":
        with (capsule / "model-calls.jsonl").open("a") as fh:
            fh.write('{"model":"edited"}\n')
    elif kind == "tampered_manifest":
        with (capsule / "capsule.yaml").open("a") as fh:
            fh.write("status_note: edited after sealing\n")
    elif kind == "corrupt_envelope":
        (seal / "manifest.dsse").write_bytes(b"{ not a dsse envelope")
    elif kind == "seal_symlink":
        real = work / "real-seal"
        seal.rename(real)
        os.symlink(real, seal)
    elif kind == "seal_regular_file":
        for child in seal.iterdir():
            child.unlink()
        seal.rmdir()
        seal.write_text("not a directory")
    return capsule


def _coverage(client: TestClient, threshold: float = 0.0) -> dict:  # type: ignore[type-arg]
    resp = client.get(
        "/api/compliance/audit/coverage",
        params={"profile": "iso42001", "threshold": threshold}, headers={**HOST, "Authorization": f"Bearer {TOKEN}"},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()  # type: ignore[no-any-return]


@pytest.mark.parametrize("kind", INVALID_KINDS)
def test_a_tampered_capsule_fails_the_gate_and_is_named(
    stack: tuple[TestClient, Path], tmp_path: Path, kind: str
) -> None:
    client, store = stack
    _make(store, kind, tmp_path / "w")
    body = _coverage(client)  # threshold 0.0: the score alone always passes
    assert body["threshold_met"] is True  # existing key, unchanged meaning
    assert body["gate_passed"] is False
    assert [(f["code"], f["capsule_id"]) for f in body["findings"]] == [("seal_invalid", "cap")]


@pytest.mark.parametrize("kind", ["valid", "absent"])
def test_valid_and_absent_seals_leave_the_gate_as_it_was(
    stack: tuple[TestClient, Path], tmp_path: Path, kind: str
) -> None:
    client, store = stack
    _make(store, kind, tmp_path / "w")
    body = _coverage(client)
    notices = [] if kind == "valid" else ["integrity_not_established"]
    assert [f["code"] for f in body["findings"]] == notices
    assert body["gate_passed"] is True and body["threshold_met"] is True


def test_the_gate_still_fails_below_the_threshold_without_a_blocking_finding(
    stack: tuple[TestClient, Path], tmp_path: Path
) -> None:
    client, store = stack
    _make(store, "absent", tmp_path / "w")
    body = _coverage(client, threshold=1.0)
    assert body["threshold_met"] is False and body["gate_passed"] is False
    assert [f["code"] for f in body["findings"]] == ["integrity_not_established"]


def test_the_report_route_carries_the_finding(
    stack: tuple[TestClient, Path], tmp_path: Path
) -> None:
    client, store = stack
    cap = _make(store, "tampered_member", tmp_path / "w")
    resp = client.post(
        "/api/compliance/audit/report", headers={**HOST, "Authorization": f"Bearer {TOKEN}"},
        json={"run_id": cap.name, "profile": "iso42001"},
    )
    assert resp.status_code == 200, resp.text
    assert [f["code"] for f in resp.json()["findings"]] == ["seal_invalid"]
    assert resp.json()["gate_passed"] is False


@pytest.mark.parametrize("kind", ["valid", "absent", "tampered_member"])
def test_the_report_route_gate_is_the_exit_of_audit_map(tmp_path: Path, kind: str) -> None:
    from typer.testing import CliRunner

    from novafabric.cli.audit import app as audit_app

    store = tmp_path / "capsules"
    store.mkdir()
    client = TestClient(create_app(token=TOKEN, capsule_dir=store, db_path=tmp_path / "r.db"))
    _make(store, kind, tmp_path / "w")
    resp = client.post(
        "/api/compliance/audit/report", headers={**HOST, "Authorization": f"Bearer {TOKEN}"},
        json={"run_id": "cap", "profile": "iso42001"},
    )
    assert resp.status_code == 200, resp.text
    cli = CliRunner().invoke(
        audit_app,
        ["map", "--data-dir", str(tmp_path), "--capsule", "cap", "--profile", "iso42001"],
    )
    assert cli.exit_code in (0, 1), cli.output
    assert resp.json()["gate_passed"] is (cli.exit_code == 0)


@pytest.mark.parametrize(
    ("statuses", "codes", "passed"),
    [
        (["covered", "partial", "not_applicable"], [], True),
        (["not_applicable"], ["seal_unbound"], True),
        (["covered", "missing"], [], False),
        (["covered"], ["seal_invalid"], False),
    ],
)
def test_the_gate_of_audit_map(statuses: list[str], codes: list[str], passed: bool) -> None:
    report = AuditReport.model_construct(
        coverages=[SimpleNamespace(status=status) for status in statuses],
        findings=[AuditFinding.model_construct(code=code) for code in codes],
    )
    assert report.map_gate_passed is passed


def test_audit_map_says_that_nothing_was_scored_and_exits_as_before(tmp_path: Path) -> None:
    from typer.testing import CliRunner

    from novafabric.cli.audit import app as audit_app

    store = tmp_path / "capsules"
    store.mkdir()
    _make(store, "absent", tmp_path / "w")
    # Nothing writes tool-permission events, so this control cannot be scored.
    profile = tmp_path / "uncaptured.yaml"
    profile.write_text(yaml.safe_dump({
        "id": "uncaptured", "name": "Uncaptured", "framework": "test", "version": "1",
        "controls": [{
            "id": "C1", "title": "t", "description": "d", "framework": "test",
            "evidence_requirements": [{"evidence_type": "tool_permissions", "description": "d"}],
        }],
    }))
    args = ["map", "--data-dir", str(tmp_path), "--capsule", "cap", "--profile", str(profile)]
    words = "Nothing was scored: no control could be scored, so the gate was not applied."
    table = CliRunner().invoke(audit_app, args)
    assert table.exit_code == 0, table.output
    assert words in " ".join(table.output.split())
    as_json = CliRunner().invoke(audit_app, [*args, "--json"])
    assert as_json.exit_code == 0, as_json.output
    assert words not in " ".join(as_json.output.split())
