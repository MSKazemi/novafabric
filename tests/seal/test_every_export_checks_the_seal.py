"""Every command that exports from a capsule checks the seal's digests first.

A sealed file edited after sealing is tampered content. No transport or attestation
format carries it out, and no flag waives that. A regulatory report is still
written, because a filing deadline does not wait, and it says what the seal does
not support.
"""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient

from novafabric.cli.main import app
from novafabric.compliance.export import annex_iv
from novafabric.serve.app import create_app
from novafabric.session import add_member, new_session, save_session
from novafabric.trust.novaseal.capsule_verify import SEAL_REASONS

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


def _session(capsule: Path, tmp: Path) -> str:
    root = tmp / "sessions"
    manifest = new_session(kind="conversation")
    save_session(manifest, root=root)
    add_member(manifest, capsule, root=root)
    save_session(manifest, root=root)
    return manifest.session_id


def _scope(capsule: Path, tmp: Path) -> str:
    path = tmp / "runs.txt"
    run_id = yaml.safe_load((capsule / "capsule.yaml").read_text())["run_id"]
    path.write_text(f"{run_id}\nrun-left-out\n")
    return str(path)


def _data_root(capsule: Path, tmp: Path) -> str:
    root = tmp / "root"
    shutil.copytree(capsule, root / "capsules" / capsule.name)
    return str(root)


EXPORTS: dict[str, Argv] = {
    "export-evidence": lambda c, o, t: [
        "export-evidence", str(c), "--key", str(_key(t)), "-o", str(o / "b.zip")],
    "export-ropa": lambda c, o, t: ["export-ropa", str(c), "--output", str(o / "ropa.json")],
    "export-aibom": lambda c, o, t: ["export-aibom", str(c), "--output", str(o / "aibom.json")],
    "export-nist-rmf": lambda c, o, t: [
        "export-nist-rmf", str(c), "--output", str(o / "nist.json")],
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
    "lineage export-prov": lambda c, o, t: [
        "lineage", "export-prov", str(c), "--output", str(o / "prov.json")],
    "lineage emit-openlineage": lambda c, o, t: [
        "lineage", "emit-openlineage", str(c), "--output", str(o / "events.ndjson")],
    "energy attest": lambda c, o, t: [
        "energy", "attest", str(c), "--rapl-base", str(t / "none"), "-o", str(o / "e.jsonl")],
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
    "evidence export-selection": lambda c, o, t: [
        "evidence", "export-selection", str(c), "--population", _scope(c, t),
        "--key", str(_key(t)), "-o", str(o / "handover.zip")],
    "evidence attest-replay": lambda c, o, t: [
        "evidence", "attest-replay", str(c), "--key", str(_key(t)), "-o", str(o / "replay.json"),
        "--output-dir", str(t / "replays")],
    "session export": lambda c, o, t: [
        "session", "export", _session(c, t), "-o", str(o / "session.zip"),
        "--session-dir", str(t / "sessions"), "--capsule-dir", str(c.parent)],
    "aibom generate": lambda c, o, t: ["aibom", "generate", str(c)],
    "dataset provenance-card": lambda c, o, t: [
        "dataset", "provenance-card", "dataset:d@1", "--source", "oci://reg/d:1", "--version", "1",
        "--hash", "0" * 64, "--from-capsule", str(c), "--out", str(o / "dataset.json")],
    "audit bundle": lambda c, o, t: [
        "audit", "bundle", "-d", _data_root(c, t), "-p", "eu-ai-act-high-risk",
        "-o", str(o / "audit.zip")],
}


#: Regulatory reports: written over a broken seal too, and they say so (A52, ADR-0197 I-2).
#: Everything in EXPORTS refuses.
REPORTS: dict[str, Argv] = {
    "export-annex-iv": lambda c, o, t: [
        "export-annex-iv", str(c), "--output-dir", str(o / "annex"), "--deployment-id", "d1"],
    "export-nis2": lambda c, o, t: [
        "export-nis2", str(c), "--output", str(o / "nis2.json"), "--incident-id", "i1"],
    "export-hipaa-proof": lambda c, o, t: [
        "export-hipaa-proof", str(c), "--output", str(o / "hipaa.json")],
    "euaiact export": lambda c, o, t: [
        "euaiact", "export", "--capsules-dir", str(c.parent), "-o", str(o / "eu.json")],
}


def _sealed(tmp_path: Path) -> Path:
    capsule = _captured(tmp_path)
    _seal(capsule, tmp_path)
    return capsule


def _run(name: str, capsule: Path, tmp_path: Path) -> tuple[int, str, list[str]]:
    out = tmp_path / "out"
    out.mkdir()
    result = runner.invoke(app, {**EXPORTS, **REPORTS}[name](capsule, out, tmp_path))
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
    elif name == "aibom generate":
        # It only writes into the capsule, and a sealed one takes no new file.
        assert code == 2 and "is sealed" in output, output[-600:]
    else:
        assert code == 0, output[-600:]


#: (method, path, body) of each HTTP route that exports from a capsule; "{id}" is the run.
ROUTES: tuple[tuple[str, str, dict[str, object] | None], ...] = (
    ("POST", "/api/compliance/export/rocrate", {"run_id": "{id}"}),
    ("POST", "/api/lineage/export-prov", {"run_id": "{id}"}),
    ("POST", "/api/compliance/export/c2pa", {"run_id": "{id}"}),
    ("POST", "/api/compliance/export/aibom", {"run_id": "{id}"}),
    ("POST", "/api/aibom/generate", {"run_id": "{id}"}),
    ("POST", "/api/compliance/export/nist-rmf", {"run_id": "{id}"}),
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


def _damage(capsule: Path, how: str) -> None:
    if how == "broken-seal":
        (capsule / ".seal" / "manifest.dsse").write_bytes(b"{}")
    else:  # a sealed file edited after sealing
        proof = capsule / "redaction-proof.json"
        proof.write_text(json.dumps(json.loads(proof.read_text()) | {"edited": True}))


#: report name -> the file it writes under the output directory
_WRITTEN = {"export-nis2": "nis2.json", "export-hipaa-proof": "hipaa.json", "euaiact export": "eu.json"}


def _document(name: str, out: Path) -> Any:
    """The written report: the object that carries the seal labels."""
    if name == "export-annex-iv":
        [path] = (out / "annex").glob("*.jsonld")
    else:
        path = out / _WRITTEN[name]
    loaded = json.loads(path.read_text())
    if name != "euaiact export":
        return loaded
    [record] = loaded
    return record


def _check_labels(name: str, document: Any) -> None:
    """Every value the report read from the capsule says it is unverifiable."""
    if name == "export-annex-iv":
        sources = {e["evidence_source"] for e in document["elements"]}
        assert "unverifiable" in sources and "capsule_verified" not in sources
    elif name == "export-nis2":
        # A phase 1 report reads no value from the capsule, so none is vouched for.
        entries = document["completeness_summary"]
        assert "capsule_verified" not in {e["evidence_source"] for e in entries}
    elif name == "export-hipaa-proof":
        assert {a["evidence_source"] for a in document["identifiers"]} == {"unverifiable"}
        assert all(a["reason"] for a in document["identifiers"])
    else:
        assert document["evidence_source"] == "unverifiable"


@pytest.mark.parametrize(
    ("how", "status"), [("broken-seal", "invalid"), ("edited-file", "digest_mismatch")]
)
@pytest.mark.parametrize("name", REPORTS)
def test_a_report_is_written_and_says_what_it_cannot_verify(
    name: str, how: str, status: str, tmp_path: Path
) -> None:
    capsule = _sealed(tmp_path)
    _damage(capsule, how)

    code, output, _ = _run(name, capsule, tmp_path)

    assert code == 0, output[-600:]
    assert f"seal_status {status}" in output, output[-600:]
    document = _document(name, tmp_path / "out")
    assert document["seal_status"] == status
    assert '"capsule_verified"' not in json.dumps(document)
    _check_labels(name, document)


@pytest.mark.parametrize("name", REPORTS)
def test_a_report_over_a_sound_seal_carries_no_seal_status(name: str, tmp_path: Path) -> None:
    code, output, _ = _run(name, _sealed(tmp_path), tmp_path)

    assert code == 0, output[-600:]
    assert "seal_status" not in output
    written = json.dumps(_document(name, tmp_path / "out"))
    assert "seal_status" not in written and "seal_reason" not in written
    assert "failed verification" not in written


@pytest.mark.parametrize("damaged", [False, True])
def test_the_annex_iv_document_stays_valid_against_its_schema(
    damaged: bool, tmp_path: Path
) -> None:
    jsonschema = pytest.importorskip("jsonschema")
    capsule = _sealed(tmp_path)
    if damaged:
        _damage(capsule, "edited-file")

    code, output, _ = _run("export-annex-iv", capsule, tmp_path)

    assert code == 0, output[-600:]
    schema = Path(annex_iv.__file__).parents[2] / "schemas" / "annex-iv-document.schema.json"
    jsonschema.validate(_document("export-annex-iv", tmp_path / "out"), json.loads(schema.read_text()))


#: Routes that serve a report, and where the seal status sits in the answer.
REPORT_ROUTES: tuple[tuple[str, str, dict[str, object] | None, str | None], ...] = (
    ("GET", "/api/compliance/annex-iv?run_id={id}&deployment_id=d1", None, "document"),
    ("GET", "/api/compliance/nis2?run_id={id}&incident_id=i1", None, "report"),
    ("POST", "/api/compliance/export/hipaa-proof", {"run_id": "{id}"}, None),
    ("POST", "/api/compliance/euaiact/export", {}, "records"),
)


@pytest.mark.parametrize(
    ("method", "path", "body", "inside"), REPORT_ROUTES, ids=[r[1].split("?")[0] for r in REPORT_ROUTES]
)
def test_a_report_route_answers_and_says_what_it_cannot_verify(
    method: str, path: str, body: dict[str, object] | None, inside: str | None, tmp_path: Path
) -> None:
    capsule = _sealed(tmp_path)
    _damage(capsule, "edited-file")
    client = TestClient(
        create_app(token=TOKEN, capsule_dir=capsule.parent, db_path=tmp_path / "r.db")
    )
    sent = None if body is None else {k: str(v).replace("{id}", capsule.name) for k, v in body.items()}

    response = client.request(
        method,
        path.replace("{id}", capsule.name),
        json=sent,
        headers={"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"},
    )

    assert response.status_code == 200, f"{response.status_code} {response.text[:300]}"
    answer = response.json() if inside is None else response.json()[inside]
    if inside == "records":
        [answer] = answer
    assert answer["seal_status"] == "digest_mismatch"
    assert '"capsule_verified"' not in response.text


@pytest.mark.parametrize("how", ["broken-seal", "edited-file", "added-file"])
@pytest.mark.parametrize("name", REPORTS)
def test_seal_reason_is_short_and_holds_nothing_from_the_capsule(
    name: str, how: str, tmp_path: Path
) -> None:
    capsule = _sealed(tmp_path)
    added = "patient-jane-doe-" + "x" * 200 + ".txt"
    if how == "added-file":
        (capsule / added).write_text("SECRET-CONTENT-OF-THE-CAPSULE\n")
    else:
        _damage(capsule, how)

    code, output, _ = _run(name, capsule, tmp_path)

    assert code == 0, output[-600:]
    reason = _document(name, tmp_path / "out")["seal_reason"]
    assert 0 < len(reason) <= 200
    assert "patient-jane-doe" not in reason and "SECRET-CONTENT" not in reason
    assert str(capsule) not in reason
    if how == "added-file":
        assert reason == "1 file(s) added after sealing were not read"
    else:
        assert reason in SEAL_REASONS
