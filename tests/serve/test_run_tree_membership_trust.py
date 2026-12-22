"""``GET /api/runs/{run_id}/tree`` says whether each node's parent and role are signed.

The route reads a capsule's parent and role from ``capsule.json``. Each node carries
``membership_verified`` (additive, always present): ``true`` when a valid seal names
that file and it still matches, ``false`` when the capsule is sealed and the seal does
not cover it, ``null`` when the capsule is not sealed.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from _sealed_capsule import pin_signer_ca, seal_home  # noqa: E402
from assurance_challenge import corpus  # noqa: E402
from seal._x509_pki import make_pki  # noqa: E402

from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "test-token-1234567890abcdef"
HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}
PARENT = "run-parent"


@pytest.fixture
def base(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    seal_home(tmp_path / "home", monkeypatch)
    root = tmp_path / "capsules"
    root.mkdir()
    return root


def _capsule(
    root: Path,
    run_id: str,
    *,
    parent: str | None = None,
    role: str = "STANDALONE",
    sealed: bool = True,
    covered: bool = True,
) -> Path:
    capsule = root / run_id
    node = json.dumps(
        {"run_id": run_id, "parent_run_id": parent, "capsule_role": role, "status": "success"}
    )
    fields = corpus.manifest()
    fields["run_id"] = run_id
    content = dict(corpus.files())
    if covered:
        content["capsule.json"] = node
    written = corpus.write(capsule, content, fields)
    if sealed:
        corpus.seal(capsule, written)
    if not covered:
        (capsule / "capsule.json").write_text(node)
    return capsule


def _tree(root: Path, tmp_path: Path) -> dict[str, Any]:
    app = create_app(token=TOKEN, capsule_dir=root, db_path=tmp_path / "registry.db")
    response = TestClient(app).get(f"/api/runs/{PARENT}/tree", headers=HEADERS)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def _members(body: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {c["run_id"]: c for c in body["root"]["children"]}


def test_each_node_says_whether_its_membership_is_signed(base: Path, tmp_path: Path) -> None:
    _capsule(base, PARENT, role="PARENT")
    _capsule(base, "run-good", parent=PARENT, role="CHILD")
    _capsule(base, "run-late", parent=PARENT, role="CHILD", covered=False)
    _capsule(base, "run-plain", parent=PARENT, role="CHILD", sealed=False)
    body = _tree(base, tmp_path)
    members = _members(body)
    assert body["root"]["membership_verified"] is True
    assert members["run-good"]["membership_verified"] is True
    assert members["run-late"]["membership_verified"] is False
    assert members["run-plain"]["membership_verified"] is None


def test_an_edit_after_sealing_is_not_verified(base: Path, tmp_path: Path) -> None:
    _capsule(base, PARENT, role="PARENT")
    edited = _capsule(base, "run-edited", parent=PARENT, role="CHILD")
    (edited / "capsule.json").write_text(
        json.dumps({"run_id": "run-edited", "parent_run_id": PARENT, "capsule_role": "ROOT"})
    )
    node = _members(_tree(base, tmp_path))["run-edited"]
    assert node["membership_verified"] is False


def test_a_broken_seal_is_not_verified_and_is_still_flagged(base: Path, tmp_path: Path) -> None:
    _capsule(base, PARENT, role="PARENT")
    broken = _capsule(base, "run-broken", parent=PARENT, role="CHILD")
    (broken / "outputs" / "stdout.txt").write_text("edited after sealing\n")
    node = _members(_tree(base, tmp_path))["run-broken"]
    assert (node["membership_verified"], node["seal_invalid"]) == (False, True)


def test_a_synthetic_placeholder_claims_nothing(base: Path, tmp_path: Path) -> None:
    _capsule(base, "run-orphan", parent=PARENT, role="CHILD")
    body = _tree(base, tmp_path)
    assert body["root"]["is_synthetic"] is True
    assert body["root"]["membership_verified"] is None


def test_a_seal_the_pinned_ca_did_not_issue_is_not_verified(
    base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Valid signature and digests, signed by a key outside the pinned chain."""
    pki = make_pki("pinned")
    pin_signer_ca(tmp_path, monkeypatch, signer=make_pki("other").leaf, trusted=pki)
    _capsule(base, PARENT, role="PARENT")
    _capsule(base, "run-good", parent=PARENT, role="CHILD")
    body = _tree(base, tmp_path)
    assert body["root"]["membership_verified"] is False
    assert _members(body)["run-good"]["membership_verified"] is False


def test_a_seal_the_pinned_ca_issued_is_verified(
    base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pki = make_pki("pinned")
    pin_signer_ca(tmp_path, monkeypatch, signer=pki.leaf, trusted=pki)
    _capsule(base, PARENT, role="PARENT")
    _capsule(base, "run-good", parent=PARENT, role="CHILD")
    body = _tree(base, tmp_path)
    assert body["root"]["membership_verified"] is True
    assert _members(body)["run-good"]["membership_verified"] is True
