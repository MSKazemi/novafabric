"""A capsule or bundle that cannot be examined is not reported as absent."""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from novafabric._capsule_manifest import entry_exists
from novafabric.mcp.evidence_tools import EvidenceScope, EvidenceToolError

pytestmark = pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0, reason="needs enforced file permissions"
)


@pytest.fixture
def root(tmp_path: Path) -> Iterator[Path]:
    scope = tmp_path / "runs"
    (scope / "c").mkdir(parents=True)
    (scope / "c" / "capsule.yaml").write_text("run_id: c\n")
    (scope / "b.zip").write_bytes(b"x")
    yield scope
    scope.chmod(0o755)
    (scope / "c").chmod(0o755)


def _code(call: Callable[..., Any], name: str) -> str:
    with pytest.raises(EvidenceToolError) as caught:
        call(name)
    return caught.value.code


@pytest.mark.parametrize("locked", ["c", "."])
def test_an_unexaminable_capsule_is_unreadable(root: Path, locked: str) -> None:
    scope = EvidenceScope.from_paths([root])
    (root / locked).chmod(0)
    for tool in (scope.get_capsule_summary, scope.verify_capsule, scope.replay_support):
        assert _code(tool, "c") == "capsule_unreadable"


def test_an_unexaminable_bundle_is_unreadable(root: Path) -> None:
    scope = EvidenceScope.from_paths([root])
    root.chmod(0)
    assert _code(scope.verify_bundle, "b.zip") == "bundle_unreadable"


def test_an_absent_name_is_still_not_found(root: Path) -> None:
    scope = EvidenceScope.from_paths([root])
    assert _code(scope.get_capsule_summary, "nope") == "capsule_not_found"
    assert _code(scope.get_capsule_summary, "x" * 255) == "capsule_not_found"
    # Longer than any file name: refused as a name, before the file system is asked.
    assert _code(scope.get_capsule_summary, "x" * 300) == "invalid_argument"
    assert _code(scope.verify_bundle, "nope.zip") == "bundle_not_found"
    assert scope.get_capsule_summary("c")["capsule"] == "c"


@pytest.mark.parametrize(
    ("locked", "mode"),
    [(".seal", 0), (".seal", 0o444), (".seal/manifest.dsse", 0)],
    ids=["seal-directory", "seal-directory-not-searchable", "envelope"],
)
def test_a_seal_that_cannot_be_read_is_named_by_every_tool(
    tmp_path: Path, sealed: Callable[[Path, str], Path], locked: str, mode: int
) -> None:
    root = tmp_path / "scope"
    root.mkdir()
    capsule = sealed(root, "c")
    sealed(root, "other")
    scope = EvidenceScope.from_paths([root])
    before = (capsule / locked).stat().st_mode
    (capsule / locked).chmod(mode)
    try:
        for tool in (
            scope.get_capsule_summary,
            scope.get_capsule_lineage,
            lambda name: scope.diff_capsules(name, "other"),
            lambda name: scope.diff_capsules("other", name),
        ):
            with pytest.raises(EvidenceToolError) as caught:
                tool("c")
            assert caught.value.code == "capsule_unreadable"
            assert "seal cannot be read: no permission" in caught.value.message
            assert str(tmp_path) not in caught.value.message
        verified = scope.verify_capsule("c")
        assert (verified["sealed"], verified["valid"]) == (True, False)
        assert "the seal cannot be read" in verified["errors"]
        assert scope.replay_support("c")["seal"]["state"] == "invalid"
        listed = scope.list_capsules()["capsules"]
        assert [(c["capsule"], c["sealed"]) for c in listed] == [("c", True), ("other", True)]
    finally:
        (capsule / locked).chmod(before)


def test_a_seal_linked_to_a_locked_directory_is_refused(
    tmp_path: Path, sealed: Callable[[Path, str], Path]
) -> None:
    root = tmp_path / "scope"
    root.mkdir()
    capsule = sealed(root, "c")
    moved = tmp_path / "moved-seal"
    (capsule / ".seal").rename(moved)
    (capsule / ".seal").symlink_to(moved)
    moved.chmod(0)
    try:
        scope = EvidenceScope.from_paths([root])
        assert _code(scope.get_capsule_summary, "c") == "capsule_unreadable"
        verified = scope.verify_capsule("c")
        assert (verified["valid"], verified["tampered"]) == (False, True)
    finally:
        moved.chmod(0o755)


def test_a_manifest_linked_into_a_locked_directory_fails_verification(
    tmp_path: Path, sealed: Callable[[Path, str], Path]
) -> None:
    root = tmp_path / "scope"
    root.mkdir()
    capsule = sealed(root, "c")
    locked = tmp_path / "locked"
    locked.mkdir()
    (capsule / "capsule.yaml").rename(locked / "capsule.yaml")
    (capsule / "capsule.yaml").symlink_to(locked / "capsule.yaml")
    locked.chmod(0)
    try:
        verified = EvidenceScope.from_paths([root]).verify_capsule("c")
    finally:
        locked.chmod(0o755)
    assert (verified["sealed"], verified["valid"]) == (True, False)
    assert any("capsule.yaml" in error for error in verified["errors"])


def test_a_name_that_no_file_can_have_is_absent(tmp_path: Path) -> None:
    (tmp_path / "loop").symlink_to("loop")
    for rel in ("nope", "a\0b", "x" * 300, "loop/manifest.dsse"):
        assert entry_exists(tmp_path, rel) is False
    assert entry_exists(tmp_path, "loop") is True


@pytest.mark.parametrize("name", ["c", "b.zip"])
def test_a_readable_match_is_not_chosen_past_an_unexaminable_scope(
    root: Path, tmp_path: Path, name: str
) -> None:
    other = tmp_path / "other"
    (other / "c").mkdir(parents=True)
    (other / "c" / "capsule.yaml").write_text("run_id: c\n")
    (other / "b.zip").write_bytes(b"x")
    scope = EvidenceScope.from_paths([other, root])
    root.chmod(0)

    if name == "c":
        assert _code(scope.get_capsule_summary, name) == "capsule_unreadable"
        assert scope.get_capsule_summary(name, root=0)["capsule"] == "c"
    else:
        assert _code(scope.verify_bundle, name) == "bundle_unreadable"
        # Named by scope, the readable one is opened (and is not a real bundle).
        with pytest.raises(EvidenceToolError, match="BadZipFile"):
            scope.verify_bundle(name, root=0)
