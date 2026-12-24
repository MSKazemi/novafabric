"""A capsule or bundle that cannot be examined is not reported as absent."""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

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
