"""Every export that copies capsule files refuses what ``nova export-blob`` refuses.

A capsule whose ``redaction-proof.json`` records ``unsafe_skips``, or that has no
usable proof, is not exported unless the operator passes the waiver.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml
from science.conftest import RUN_ID as SCIENCE_RUN_ID
from science.conftest import make_capsule as make_science_capsule
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.session import add_member, new_session, save_session

runner = CliRunner()

RUN = "01HZ8T0A00YZ2K7N9DPBYK2W01"
PROOF = "redaction-proof.json"
WAIVER = "--allow-unsafe-skips"

#: What makes each state's proof, and what the refusal says about it.
PROOFS: dict[str, tuple[str | None, str]] = {
    "unsafe-skips": ('{"unsafe_skips": [{"path": "model-calls.jsonl"}]}', "unsafe_skips"),
    "no-proof": (None, "redaction-proof.json"),
    "torn-proof": ('{"unsafe_', "redaction-proof.json"),
}


def _set_proof(capsule: Path, text: str | None) -> None:
    proof = capsule / PROOF
    proof.unlink(missing_ok=True)
    if text is not None:
        proof.write_text(text)


def _capsule(root: Path) -> Path:
    capsule = root / "capsules" / RUN
    (capsule / "inputs").mkdir(parents=True)
    (capsule / "outputs").mkdir()
    (capsule / "capsule.yaml").write_text(
        yaml.safe_dump(
            {"run_id": RUN, "status": "success", "created_at": "2026-07-15T09:00:00Z"}
        )
    )
    (capsule / "model-calls.jsonl").write_text(json.dumps({"model": "gpt-4"}) + "\n")
    (capsule / "lineage.jsonl").write_text(json.dumps({"edge_type": "contains"}) + "\n")
    _set_proof(capsule, "{}")
    return capsule


def _session(capsule: Path, tmp: Path) -> list[str]:
    root = tmp / "sessions"
    manifest = new_session(kind="conversation")
    save_session(manifest, root=root)
    add_member(manifest, capsule, root=root)
    save_session(manifest, root=root)
    return [
        "session", "export", manifest.session_id, "-o", str(tmp / "out" / "session.zip"),
        "--session-dir", str(root), "--capsule-dir", str(capsule.parent),
    ]


Argv = Callable[[Path, Path], list[str]]

EXPORTS: dict[str, Argv] = {
    "session export": _session,
    "export-rocrate": lambda c, t: [
        "export-rocrate", str(c), "--output", str(t / "out" / "crate.zip")],
    "audit bundle": lambda c, t: [
        "audit", "bundle", "--data-dir", str(c.parents[1]),
        "--output", str(t / "out" / "audit.zip")],
    "export-examiner bagit": lambda c, t: [
        "export-examiner", "bagit", c.name, "-d", str(c), "-o", str(t / "out")],
    "export-blob": lambda c, t: ["export-blob", "-c", str(c), "--dest", str(t / "out")],
}


@pytest.fixture(autouse=True)
def _home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))


def _written(tmp_path: Path) -> list[Path]:
    return [p for p in (tmp_path / "out").rglob("*") if p.is_file()]


@pytest.mark.parametrize("state", PROOFS)
@pytest.mark.parametrize("name", EXPORTS)
def test_refused_with_nothing_written(name: str, state: str, tmp_path: Path) -> None:
    capsule = _capsule(tmp_path)
    argv = EXPORTS[name](capsule, tmp_path)
    (tmp_path / "out").mkdir(exist_ok=True)
    text, said = PROOFS[state]
    _set_proof(capsule, text)

    result = runner.invoke(app, argv)

    assert result.exit_code != 0, result.output
    assert said in " ".join(result.output.split()), result.output
    assert _written(tmp_path) == []


@pytest.mark.parametrize("state", PROOFS)
@pytest.mark.parametrize("name", EXPORTS)
def test_the_waiver_exports_it(name: str, state: str, tmp_path: Path) -> None:
    capsule = _capsule(tmp_path)
    argv = EXPORTS[name](capsule, tmp_path)
    (tmp_path / "out").mkdir(exist_ok=True)  # `audit bundle` makes no folder, as `open` does
    _set_proof(capsule, PROOFS[state][0])

    result = runner.invoke(app, [*argv, WAIVER])

    assert result.exit_code == 0, result.output
    assert _written(tmp_path)


@pytest.mark.parametrize("name", EXPORTS)
def test_a_redacted_capsule_needs_no_waiver(name: str, tmp_path: Path) -> None:
    argv = EXPORTS[name](_capsule(tmp_path), tmp_path)
    (tmp_path / "out").mkdir(exist_ok=True)

    result = runner.invoke(app, argv)

    assert result.exit_code == 0, result.output
    assert _written(tmp_path)


@pytest.mark.parametrize("state", PROOFS)
def test_the_science_crate_has_the_same_gate(state: str, tmp_path: Path) -> None:
    capsule = make_science_capsule(tmp_path / "science")
    assert capsule.name == SCIENCE_RUN_ID
    # Editing a sealed proof would be refused as tampering; the gate is for unsealed ones.
    for part in sorted((capsule / ".seal").iterdir()):
        part.unlink()
    (capsule / ".seal").rmdir()
    _set_proof(capsule, PROOFS[state][0])
    argv = [
        "export-rocrate-science", "--capsule", str(capsule), "--out", str(tmp_path / "out")]

    refused = runner.invoke(app, argv)
    assert refused.exit_code == 1, refused.output
    assert _written(tmp_path) == []

    waived = runner.invoke(app, [*argv, WAIVER])
    assert waived.exit_code == 0, waived.output
    assert _written(tmp_path)


def test_one_member_refuses_the_whole_session(tmp_path: Path) -> None:
    from novafabric.session import SessionBundleError, export_session_bundle

    clean = _capsule(tmp_path)
    other = clean.parent / "01HZ8T1B00YZ2K7N9DPBYK2W02"
    other.mkdir()
    (other / "capsule.yaml").write_text(yaml.safe_dump({"run_id": other.name}))
    _set_proof(other, PROOFS["unsafe-skips"][0])
    root = tmp_path / "sessions"
    manifest = new_session(kind="conversation")
    save_session(manifest, root=root)
    for member in (clean, other):
        add_member(manifest, member, root=root)
    save_session(manifest, root=root)
    out = tmp_path / "out" / "session.zip"

    with pytest.raises(SessionBundleError, match=other.name):
        export_session_bundle(manifest.session_id, out, root=root, capsule_base=clean.parent)

    assert _written(tmp_path) == []


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/api/compliance/export/rocrate", {"run_id": RUN}),
        ("/api/compliance/audit/bundle", {}),
        ("/api/compliance/examiner/bagit", {"run_id": RUN}),
    ],
    ids=["rocrate", "audit-bundle", "bagit"],
)
def test_a_server_export_answers_409_until_waived(
    path: str, body: dict[str, Any], tmp_path: Path
) -> None:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from novafabric.serve.app import create_app

    capsule = _capsule(tmp_path)
    _set_proof(capsule, PROOFS["unsafe-skips"][0])
    token = "redaction-gate-0123456789abcdef"
    client = TestClient(
        create_app(
            token=token, capsule_dir=capsule.parent, db_path=tmp_path / "r.db",
            static_dir=None,
        )
    )
    headers = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {token}"}

    with client:
        refused = client.post(path, json=body, headers=headers)
        mistyped = client.post(
            path, json={**body, "allow_unsafe_skips": "false"}, headers=headers
        )
        waived = client.post(
            path, json={**body, "allow_unsafe_skips": True}, headers=headers
        )

    assert refused.status_code == 409, refused.text
    assert "allow_unsafe_skips" in refused.text and str(tmp_path) not in refused.text
    assert mistyped.status_code == 422, mistyped.text
    assert waived.status_code == 200, waived.text
