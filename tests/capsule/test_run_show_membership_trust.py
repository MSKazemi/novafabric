"""``nova run show`` says whether a capsule's place in the tree rests on signed content.

A capsule's parent (``parent_run_id``) and role (``capsule_role``) are read from its
``capsule.json``. That file is part of the seal only when the seal's digests name it
and the bytes still match, so on a sealed capsule an edit to it must not read as fact.

Each node answers ``membership_verified``:

* ``true``  -- a valid seal names ``capsule.json`` and the file still matches it;
* ``false`` -- the capsule is sealed but the seal does not cover ``capsule.json``
  (edited since, added after sealing, or the seal is broken);
* ``null``  -- the capsule is not sealed: there is no signed content to check, so the
  file is read as before and nothing is claimed about it.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from _sealed_capsule import pin_signer_ca, seal_home  # noqa: E402
from assurance_challenge import corpus  # noqa: E402
from seal._x509_pki import make_pki  # noqa: E402

from novafabric.capsule.tree_assembler import CapsuleTreeAssembler  # noqa: E402
from novafabric.cli.main import app  # noqa: E402

PARENT = "run-parent"


@pytest.fixture
def spool(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    seal_home(tmp_path / "home", monkeypatch)
    root = tmp_path / "spool"
    root.mkdir()
    return root


def _node(run_id: str, parent: str | None, role: str) -> str:
    return json.dumps(
        {"run_id": run_id, "parent_run_id": parent, "capsule_role": role, "status": "success"}
    )


def _capsule(
    root: Path,
    run_id: str,
    *,
    parent: str | None = None,
    role: str = "STANDALONE",
    sealed: bool = True,
    covered: bool = True,
) -> Path:
    """A capsule in *root*; its ``capsule.json`` is sealed in, or added after sealing."""
    capsule = root / run_id
    fields = corpus.manifest()
    fields["run_id"] = run_id
    content = dict(corpus.files())
    if covered:
        content["capsule.json"] = _node(run_id, parent, role)
    written = corpus.write(capsule, content, fields)
    if sealed:
        corpus.seal(capsule, written)
    if not covered:
        (capsule / "capsule.json").write_text(_node(run_id, parent, role))
    return capsule


def _tree(root: Path) -> dict[str, Any]:
    done = CliRunner().invoke(
        app, ["run", "show", str(root / PARENT), "--with-children", "--output", "json"]
    )
    assert done.exit_code == 0, done.output
    tree: dict[str, Any] = json.loads(done.stdout)
    return tree


def _children(root: Path) -> dict[str, dict[str, Any]]:
    return {c["run_id"]: c for c in _tree(root)["children"]}


def _store(root: Path) -> None:
    _capsule(root, PARENT, role="PARENT")


def test_a_child_whose_capsule_json_the_seal_covers_is_verified(spool: Path) -> None:
    _store(spool)
    _capsule(spool, "run-good", parent=PARENT, role="CHILD")
    child = _children(spool)["run-good"]
    assert (child["capsule_role"], child["membership_verified"]) == ("CHILD", True)


def test_an_edit_to_capsule_json_on_a_sealed_capsule_is_not_verified(spool: Path) -> None:
    _store(spool)
    edited = _capsule(spool, "run-edited")  # sealed as a standalone capsule
    (edited / "capsule.json").write_text(_node("run-edited", PARENT, "CHILD"))
    child = _children(spool)["run-edited"]
    assert child["membership_verified"] is False


def test_a_capsule_json_added_after_sealing_is_not_verified(spool: Path) -> None:
    _store(spool)
    _capsule(spool, "run-late", parent=PARENT, role="CHILD", covered=False)
    assert _children(spool)["run-late"]["membership_verified"] is False


def test_an_unsealed_child_is_read_from_capsule_json_and_claims_nothing(spool: Path) -> None:
    _store(spool)
    _capsule(spool, "run-plain", parent=PARENT, role="CHILD", sealed=False)
    child = _children(spool)["run-plain"]
    assert (child["capsule_role"], child["membership_verified"]) == ("CHILD", None)


def test_the_root_says_it_too(spool: Path) -> None:
    _store(spool)
    assert _tree(spool)["membership_verified"] is True


def test_the_table_marks_only_the_unverified_child(spool: Path) -> None:
    _store(spool)
    _capsule(spool, "run-good", parent=PARENT, role="CHILD")
    _capsule(spool, "run-late", parent=PARENT, role="CHILD", covered=False)
    done = CliRunner().invoke(app, ["run", "show", str(spool / PARENT), "--with-children"])
    assert done.exit_code == 0, done.output
    lines = {
        next(word for word in line.split() if word.startswith("run-")): line
        for line in done.output.splitlines()
        if "CHILD" in line
    }
    assert "unverified" in lines["run-late"]
    assert "unverified" not in lines["run-good"]


def test_the_plain_child_listing_carries_the_same_field(spool: Path) -> None:
    _store(spool)
    _capsule(spool, "run-late", parent=PARENT, role="CHILD", covered=False)
    (child,) = CapsuleTreeAssembler(spool).get_children(PARENT, verify_membership=True)
    assert child["membership_verified"] is False
    done = CliRunner().invoke(app, ["run", "show", str(spool / PARENT), "--output", "json"])
    assert [c["membership_verified"] for c in json.loads(done.stdout)] == [False]


# -- an unsealed member of a tree that has sealed members ---------------------


def _marked(output: str) -> dict[str, bool]:
    """``{run_id: the line says "(unsealed)"}`` for each run in the text output."""
    return {
        next(word for word in line.split() if word.startswith("run-")): "(unsealed)" in line
        for line in output.splitlines()
        if "run-" in line and not line.startswith("Children of")
    }


def _show_text(spool: Path, *args: str) -> str:
    done = CliRunner().invoke(app, ["run", "show", str(spool / PARENT), *args])
    assert done.exit_code == 0, done.output
    return done.output


def test_an_unsealed_member_of_a_sealed_tree_is_marked(spool: Path) -> None:
    _store(spool)
    _capsule(spool, "run-good", parent=PARENT, role="CHILD")
    _capsule(spool, "run-plain", parent=PARENT, role="CHILD", sealed=False)
    assert _marked(_show_text(spool, "--with-children")) == {
        PARENT: False, "run-good": False, "run-plain": True,
    }


def test_an_unsealed_member_is_marked_in_the_plain_listing_too(spool: Path) -> None:
    _store(spool)
    _capsule(spool, "run-good", parent=PARENT, role="CHILD")
    _capsule(spool, "run-plain", parent=PARENT, role="CHILD", sealed=False)
    assert _marked(_show_text(spool)) == {"run-good": False, "run-plain": True}


def test_the_mark_follows_a_sealed_parent_alone(spool: Path) -> None:
    _store(spool)
    _capsule(spool, "run-plain", parent=PARENT, role="CHILD", sealed=False)
    assert _marked(_show_text(spool))["run-plain"] is True


def test_a_tree_with_nothing_sealed_has_no_marks(spool: Path) -> None:
    _capsule(spool, PARENT, role="PARENT", sealed=False)
    _capsule(spool, "run-plain", parent=PARENT, role="CHILD", sealed=False)
    assert "(unsealed)" not in _show_text(spool, "--with-children")
    assert "(unsealed)" not in _show_text(spool)


def test_json_still_says_null_for_an_unsealed_member(spool: Path) -> None:
    _store(spool)
    _capsule(spool, "run-plain", parent=PARENT, role="CHILD", sealed=False)
    assert _children(spool)["run-plain"]["membership_verified"] is None


# -- the signer the profile pins ----------------------------------------------


def _pinned_tree(spool: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, signer: str) -> None:
    pki = make_pki("pinned")
    pin_signer_ca(
        tmp_path,
        monkeypatch,
        signer=pki.leaf if signer == "pinned" else make_pki("other").leaf,
        trusted=pki,
    )
    _store(spool)
    _capsule(spool, "run-good", parent=PARENT, role="CHILD")


def test_a_seal_the_pinned_ca_did_not_issue_is_not_verified(
    spool: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Valid signature and digests, signed by a key outside the pinned chain."""
    _pinned_tree(spool, tmp_path, monkeypatch, signer="other")
    assert _tree(spool)["membership_verified"] is False
    assert _children(spool)["run-good"]["membership_verified"] is False


def test_a_seal_the_pinned_ca_issued_is_verified(
    spool: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _pinned_tree(spool, tmp_path, monkeypatch, signer="pinned")
    assert _tree(spool)["membership_verified"] is True
    assert _children(spool)["run-good"]["membership_verified"] is True
