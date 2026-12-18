"""Every command that exports from a capsule checks the seal's digests first.

A sealed file edited after sealing is tampered content. No export carries it out
under the exporter's name, and no flag waives that.
"""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient

from novafabric.cli.main import app
from novafabric.serve.app import create_app

from .test_uncovered_evidence import (  # noqa: F401 — _isolated is an autouse fixture
    TOKEN,
    _captured,
    _isolated,
    _key,
    _seal,
    runner,
)

#: command name -> argv for (capsule, out directory, tmp_path)
Argv = Callable[[Path, Path, Path], list[str]]


def _catalog(tmp: Path) -> str:
    path = tmp / "catalog.json"
    path.write_text(json.dumps([{"control_id": "A.1", "evidence_kind": "capsule"}]))
    return str(path)


def _data_root(capsule: Path, tmp: Path) -> str:
    root = tmp / "root"
    shutil.copytree(capsule, root / "capsules" / capsule.name)
    return str(root)


EXPORTS: dict[str, Argv] = {
    "export-evidence": lambda c, o, t: [
        "export-evidence", str(c), "--key", str(_key(t)), "-o", str(o / "b.zip")],
    "export-annex-iv": lambda c, o, t: [
        "export-annex-iv", str(c), "--output-dir", str(o / "annex"), "--deployment-id", "d1"],
    "export-nis2": lambda c, o, t: [
        "export-nis2", str(c), "--output", str(o / "nis2.json"), "--incident-id", "i1"],
    "export-ropa": lambda c, o, t: ["export-ropa", str(c), "--output", str(o / "ropa.json")],
    "export-aibom": lambda c, o, t: ["export-aibom", str(c), "--output", str(o / "aibom.json")],
    "export-hipaa-proof": lambda c, o, t: [
        "export-hipaa-proof", str(c), "--output", str(o / "hipaa.json")],
    "export-nist-rmf": lambda c, o, t: [
        "export-nist-rmf", str(c), "--output", str(o / "nist.json")],
    "export-html": lambda c, o, t: ["export", str(c), "--html", "--output", str(o / "report.html")],
    "export-blob": lambda c, o, t: ["export-blob", "--dest", str(o / "blobs"), "-c", str(c)],
    "export-rocrate": lambda c, o, t: ["export-rocrate", str(c), "--output", str(o / "ro")],
    "export-rocrate-science": lambda c, o, t: [
        "export-rocrate-science", "--capsule", str(c), "--out", str(o / "sci")],
    "export-c2pa": lambda c, o, t: ["export-c2pa", str(c), "--output", str(o / "c2pa.json")],
    "export-system-card": lambda c, o, t: [
        "export-system-card", str(c), "--output", str(o / "card.json")],
    "export-adverse-action": lambda c, o, t: [
        "export-adverse-action", "--run-id", str(c), "--out", str(o / "aa.json")],
    "export-cat": lambda c, o, t: ["export-cat", "--run-id", str(c), "--out", str(o / "cat.json")],
    "export-examiner bagit": lambda c, o, t: [
        "export-examiner", "bagit", c.name, "-o", str(o), "-d", str(c)],
    "export-examiner iso42001": lambda c, o, t: [
        "export-examiner", "iso42001", "-o", str(o / "iso.zip"), "-d", str(c.parent),
        "--period", "2000-01-01/2100-01-01"],
    "export-examiner pccp": lambda c, o, t: [
        "export-examiner", "pccp", "-b", c.name, "-p", c.name, "-o", str(o / "pccp.json"),
        "-d", str(c.parent)],
    "export-compliance genai-profile": lambda c, o, t: [
        "export-compliance", "genai-profile", str(c), "--out", str(o / "genai.json")],
    "export-compliance iso42001": lambda c, o, t: [
        "export-compliance", "iso42001", "--catalog", _catalog(t), "--capsule", str(c),
        "--out", str(o / "iso.json")],
    "euaiact export": lambda c, o, t: [
        "euaiact", "export", "--capsules-dir", str(c.parent), "-o", str(o / "eu.json")],
    "lineage export-prov": lambda c, o, t: [
        "lineage", "export-prov", str(c), "--output", str(o / "prov.json")],
    "eval export-inspect": lambda c, o, t: [
        "eval", "export-inspect", str(c), "-o", str(o / "inspect.json")],
    "evidence completeness": lambda c, o, t: [
        "evidence", "completeness", str(c), "--key", str(_key(t)),
        "-o", str(o / "complete.json")],
    "evidence bind": lambda c, o, t: [
        "evidence", "bind", str(c), "--profile", "eu-ai-act-high-risk", "--key", str(_key(t)),
        "-o", str(o / "bind.json")],
    "evidence bind-custody": lambda c, o, t: [
        "evidence", "bind-custody", str(c), "--key", str(_key(t)), "-o", str(o / "custody.json")],
    "evidence attest-replay": lambda c, o, t: [
        "evidence", "attest-replay", str(c), "--key", str(_key(t)), "-o", str(o / "replay.json"),
        "--output-dir", str(t / "replays")],
    "audit bundle": lambda c, o, t: [
        "audit", "bundle", "-d", _data_root(c, t), "-p", "eu-ai-act-high-risk",
        "-o", str(o / "audit.zip")],
}


def _sealed(tmp_path: Path) -> Path:
    capsule = _captured(tmp_path)
    _seal(capsule, tmp_path)
    return capsule


def _run(name: str, capsule: Path, tmp_path: Path) -> tuple[int, str, list[str]]:
    out = tmp_path / "out"
    out.mkdir()
    result = runner.invoke(app, EXPORTS[name](capsule, out, tmp_path))
    written = sorted(p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file())
    return result.exit_code, " ".join(result.output.split()), written


@pytest.mark.parametrize("name", EXPORTS)
def test_an_edited_sealed_file_is_exported_by_nothing(name: str, tmp_path: Path) -> None:
    capsule = _sealed(tmp_path)
    proof = capsule / "redaction-proof.json"
    proof.write_text(json.dumps(json.loads(proof.read_text()) | {"edited_after_seal": True}))

    code, output, written = _run(name, capsule, tmp_path)

    assert code != 0, output[-600:]
    assert "seal" in output.lower(), output[-600:]
    assert written == [], written


@pytest.mark.parametrize("name", EXPORTS)
def test_the_same_command_exports_an_unchanged_capsule(name: str, tmp_path: Path) -> None:
    code, output, _ = _run(name, _sealed(tmp_path), tmp_path)

    if name == "export-rocrate-science":
        # Past the gate: a plain capture has no science block to map.
        assert "science_provenance" in output and "seal" not in output.lower(), output[-600:]
    else:
        assert code == 0, output[-600:]


#: (method, path, body) of each HTTP route that exports from a capsule; "{id}" is the run.
ROUTES: tuple[tuple[str, str, dict[str, object] | None], ...] = (
    ("GET", "/api/compliance/annex-iv?run_id={id}&deployment_id=d1", None),
    ("GET", "/api/compliance/nis2?run_id={id}&incident_id=i1", None),
    ("POST", "/api/compliance/euaiact/export", {}),
    ("POST", "/api/compliance/export/rocrate", {"run_id": "{id}"}),
    ("POST", "/api/lineage/export-prov", {"run_id": "{id}"}),
    ("POST", "/api/compliance/export/c2pa", {"run_id": "{id}"}),
    ("POST", "/api/compliance/export/aibom", {"run_id": "{id}"}),
    ("POST", "/api/compliance/export/hipaa-proof", {"run_id": "{id}"}),
    ("POST", "/api/aibom/generate", {"run_id": "{id}"}),
    ("POST", "/api/runs/{id}/export-system-card", None),
)


@pytest.mark.parametrize(("method", "path", "body"), ROUTES, ids=[r[1].split("?")[0] for r in ROUTES])
def test_no_route_exports_from_an_edited_capsule(
    method: str, path: str, body: dict[str, object] | None, tmp_path: Path
) -> None:
    capsule = _sealed(tmp_path)
    proof = capsule / "redaction-proof.json"
    proof.write_text(json.dumps(json.loads(proof.read_text()) | {"edited_after_seal": True}))
    app_ = create_app(token=TOKEN, capsule_dir=capsule.parent, db_path=tmp_path / "r.db")
    client = TestClient(app_, raise_server_exceptions=False)
    sent = None if body is None else {k: str(v).replace("{id}", capsule.name) for k, v in body.items()}

    response = client.request(
        method,
        path.replace("{id}", capsule.name),
        json=sent,
        headers={"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"},
    )

    assert response.status_code == 409, f"{response.status_code} {response.text[:300]}"
    assert "seal" in response.json()["detail"]
    assert str(tmp_path) not in response.text


def test_the_bind_route_reports_an_edited_capsule_and_cites_nothing_changed(
    tmp_path: Path,
) -> None:
    capsule = _sealed(tmp_path)
    proof = capsule / "redaction-proof.json"
    proof.write_text(json.dumps(json.loads(proof.read_text()) | {"edited_after_seal": True}))
    client = TestClient(
        create_app(token=TOKEN, capsule_dir=capsule.parent, db_path=tmp_path / "r.db")
    )

    body = client.post(
        f"/api/evidence/{capsule.name}/bind",
        json={"profile": "eu-ai-act-high-risk"},
        headers={"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"},
    ).json()

    bindings = body["bindings"]
    assert any(f["code"] == "seal_invalid" for b in bindings for f in b.get("findings", []))
    assert "redaction-proof.json" not in [r["path"] for b in bindings for r in b["evidence_refs"]]
