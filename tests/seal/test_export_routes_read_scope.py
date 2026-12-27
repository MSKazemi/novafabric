"""The audit bundle and RO-Crate routes give a caller below ``admin`` what it may read.

``capsule.yaml`` is masked as the other read routes mask it, files and folders hidden
by their name are left out except ``.seal/``, and the archive says so.
"""

from __future__ import annotations

import base64
import io
import json
import zipfile
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient

from novafabric.serve import token_store
from novafabric.serve.app import create_app
from novafabric.serve.shown_paths import WITHHELD_REASON, shown_path

from .test_uncovered_evidence import _captured, _isolated, _seal, app, runner  # noqa: F401

SECRET = "cannot open /srv/elsewhere/key-material"
HIDDEN = (".env", ".ledger/extra.json", "outputs/.cache/x.txt", "notes/.private")
ORDINARY = ("notes/kept.txt", "outputs/sub/kept.txt")
NOTE = "LEFT-OUT.txt"
AUDIT = "/api/compliance/audit/bundle"
ROCRATE = "/api/compliance/export/rocrate"
SERVER_TOKEN = "server-token"


def _plant(capsule: Path, names: tuple[str, ...]) -> None:
    for name in names:
        (capsule / name).parent.mkdir(parents=True, exist_ok=True)
        (capsule / name).write_text(f"planted {name}")


def _run(tmp_path: Path, *, reason: bool = False, planted: tuple[str, ...] = ()) -> Path:
    capsule = _captured(tmp_path)
    (capsule / "model-calls.jsonl").write_text(json.dumps({"model": "m"}) + "\n")
    if reason:
        manifest = yaml.safe_load((capsule / "capsule.yaml").read_text())
        manifest.setdefault("metadata", {})["finalization_error"] = SECRET
        (capsule / "capsule.yaml").write_text(yaml.safe_dump(manifest))
    _plant(capsule, planted)
    return capsule


def _archive(capsule: Path, url: str, scope: str) -> dict[str, bytes]:
    """The members of the archive *url* gives a caller of *scope*."""
    client = TestClient(create_app(capsule_dir=capsule.parent, token=SERVER_TOKEN))
    token = SERVER_TOKEN
    if scope != "admin":
        token = f"issued-{scope}-" + "c" * 32
        token_store.issue(scope, token, scope=scope)
    body: dict[str, Any] = {"run_id": capsule.name} if url == ROCRATE else {}
    response = client.post(
        url,
        headers={"host": "127.0.0.1:4321", "Authorization": f"Bearer {token}"},
        json=body,
    )
    assert response.status_code == 200, response.text
    encoded = response.json()["zip_base64" if url == ROCRATE else "content_base64"]
    with zipfile.ZipFile(io.BytesIO(base64.b64decode(encoded))) as zf:
        return {name: zf.read(name) for name in zf.namelist()}


def _capsule_members(members: dict[str, bytes], capsule: Path, url: str) -> dict[str, bytes]:
    """The members that are capsule files, under their name in the capsule."""
    if url == ROCRATE:
        return {k: v for k, v in members.items() if k != "ro-crate-metadata.json"}
    prefix = f"capsules/{capsule.name}/"
    return {k.removeprefix(prefix): v for k, v in members.items() if k.startswith(prefix)}


def _said(members: dict[str, bytes], url: str) -> str:
    """What the archive says it left out; empty when it says nothing."""
    if url == ROCRATE:
        graph = json.loads(members["ro-crate-metadata.json"])["@graph"]
        root = next(e for e in graph if e["@id"] == "./")
        return "\n".join(root.get("novafabric:leftOut", []))
    return members.get(NOTE, b"").decode()


def _verify_copy(tmp_path: Path, capsule: Path, files: dict[str, bytes]) -> int:
    copy = tmp_path / "received" / capsule.name
    for name, data in files.items():
        (copy / name).parent.mkdir(parents=True, exist_ok=True)
        (copy / name).write_bytes(data)
    return runner.invoke(app, ["verify", str(copy)]).exit_code


@pytest.mark.parametrize("scope", ["read", "audit"])
@pytest.mark.parametrize("url", [AUDIT, ROCRATE], ids=["audit-bundle", "ro-crate"])
def test_below_admin_no_hidden_file_and_no_recorded_reason(
    tmp_path: Path, url: str, scope: str
) -> None:
    capsule = _run(tmp_path, reason=True, planted=HIDDEN + ORDINARY)

    members = _archive(capsule, url, scope)

    files = _capsule_members(members, capsule, url)
    assert not set(files) & set(HIDDEN)
    assert all(SECRET.encode() not in data for data in members.values())
    manifest = yaml.safe_load(files["capsule.yaml"])
    assert manifest["metadata"]["finalization_error"] == WITHHELD_REASON
    said = _said(members, url)
    assert "not complete" in said
    assert "finalization_error" in said
    assert not any(name in said for name in HIDDEN)
    if url == AUDIT:
        assert set(ORDINARY) <= set(files)
        assert f"{len(HIDDEN)} hidden file(s)" in said
    else:  # the crate packs top-level files and the seal only
        assert "1 hidden file(s)" in said


@pytest.mark.parametrize("url", [AUDIT, ROCRATE], ids=["audit-bundle", "ro-crate"])
def test_admin_gets_every_file_as_written(tmp_path: Path, url: str) -> None:
    capsule = _run(tmp_path, reason=True, planted=HIDDEN)

    members = _archive(capsule, url, "admin")

    files = _capsule_members(members, capsule, url)
    expected = set(HIDDEN) if url == AUDIT else {".env"}
    assert expected <= set(files)
    assert files["capsule.yaml"] == (capsule / "capsule.yaml").read_bytes()
    assert _said(members, url) == ""
    assert NOTE not in members


@pytest.mark.parametrize("url", [AUDIT, ROCRATE], ids=["audit-bundle", "ro-crate"])
def test_a_sealed_capsule_still_verifies_and_nothing_is_said(tmp_path: Path, url: str) -> None:
    capsule = _run(tmp_path)
    _seal(capsule, tmp_path)

    members = _archive(capsule, url, "read")

    files = _capsule_members(members, capsule, url)
    assert ".seal/manifest.dsse" in files
    assert _said(members, url) == ""
    assert NOTE not in members
    if url == AUDIT:  # the crate packs no inputs/ or outputs/, for any scope
        assert _verify_copy(tmp_path, capsule, files) == 0


@pytest.mark.parametrize("url", [AUDIT, ROCRATE], ids=["audit-bundle", "ro-crate"])
def test_sealed_with_the_reason_the_signed_copy_of_it_is_left_out(
    tmp_path: Path, url: str
) -> None:
    """Sealed after the failure: ``.seal/manifest.dsse`` holds the whole manifest."""
    capsule = _run(tmp_path, reason=True)
    _seal(capsule, tmp_path)

    members = _archive(capsule, url, "read")

    files = _capsule_members(members, capsule, url)
    assert ".seal/manifest.dsse" not in files
    assert ".seal/log-entry.json" in files
    assert all(SECRET.encode() not in data for data in members.values())
    said = _said(members, url)
    assert ".seal/manifest.dsse" in said
    assert "nova verify" in said
    assert ".seal/manifest.dsse" in _capsule_members(
        _archive(capsule, url, "admin"), capsule, url
    )


@pytest.mark.parametrize("scope", ["read", "audit", "admin"])
def test_the_report_in_the_bundle_shows_the_data_folder_as_the_report_route_does(
    tmp_path: Path, scope: str
) -> None:
    capsule = _run(tmp_path)

    members = _archive(capsule, AUDIT, scope)

    data_dir = capsule.parent.parent.resolve()
    expected = str(data_dir) if scope == "admin" else shown_path(data_dir, full=False)
    assert json.loads(members["audit-report.json"])["data_dir"] == expected


def test_the_crate_names_no_hidden_file_added_after_sealing(tmp_path: Path) -> None:
    capsule = _run(tmp_path)
    _seal(capsule, tmp_path)
    _plant(capsule, (".env", "added.json"))

    members = _archive(capsule, ROCRATE, "read")

    graph = json.loads(members["ro-crate-metadata.json"])["@graph"]
    root = next(e for e in graph if e["@id"] == "./")
    # As before, an added file is listed as not covered by the seal; a hidden one is not.
    assert [f["path"] for f in root["novafabric:notCoveredBySeal"]] == ["added.json"]
    assert "1 hidden file(s)" in _said(members, ROCRATE)


def test_the_cli_bundle_is_unchanged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    capsule = _run(tmp_path, reason=True, planted=HIDDEN)
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(capsule.parent))
    out = tmp_path / "cli.zip"

    result = runner.invoke(app, ["audit", "bundle", "-o", str(out)])

    assert result.exit_code == 0, result.output
    with zipfile.ZipFile(out) as zf:
        names = zf.namelist()
        manifest = zf.read(f"capsules/{capsule.name}/capsule.yaml")
    assert {f"capsules/{capsule.name}/{name}" for name in HIDDEN} <= set(names)
    assert NOTE not in names
    assert SECRET.encode() in manifest
