"""The throw-away OCI registry the release tests start is pinned, and pinned like CI's.

``registry:2`` is a moving tag on a rate-limited registry: each runner could pull a
different image. The tests use :data:`deploy._oci_registry.REGISTRY_IMAGE`, pinned by
digest; it must be the digest the release workflows' ``registry`` services use, so a
Dependabot bump of one is caught until the other follows.
"""

from __future__ import annotations

import re
from pathlib import Path

from ._oci_registry import REGISTRY_IMAGE

REPO = Path(__file__).resolve().parents[2]
_PINNED = re.compile(r"registry:2@sha256:[0-9a-f]{64}")
_ANY_USE = re.compile(r"""["'\s]registry:2(?:@sha256:[0-9a-f]{64})?["'\s]""")


def test_the_test_registry_image_is_pinned_by_digest() -> None:
    assert _PINNED.fullmatch(REGISTRY_IMAGE), REGISTRY_IMAGE


def test_the_workflows_pin_the_same_registry_digest() -> None:
    pins = {
        (path.name, ref)
        for path in sorted((REPO / ".github" / "workflows").glob("*.y*ml"))
        for ref in _PINNED.findall(path.read_text(encoding="utf-8"))
    }
    assert len(pins) >= 2, "expected the registry services in the release workflows"
    assert {ref for _, ref in pins} == {REGISTRY_IMAGE}, sorted(pins)


def test_no_test_starts_an_unpinned_registry() -> None:
    unpinned = [
        f"{path.relative_to(REPO)}:{n}"
        for path in sorted((REPO / "tests").rglob("*.py"))
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if _ANY_USE.search(line) and not _PINNED.search(line) and '"""' not in line
        and not line.lstrip().startswith("#")
    ]
    assert not unpinned, "use deploy._oci_registry.REGISTRY_IMAGE: " + ", ".join(unpinned)
