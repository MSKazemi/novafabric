"""A sidecar nested deeper than the JSON decoder allows is skipped, not raised.

``json.loads`` raises ``RecursionError`` (not ``ValueError``) for deep nesting,
and the 16 MiB sidecar bound leaves room for millions of ``[``. One such
``outputs/<hex>.c2pa.json`` used to abort discovery and ``build_facet`` for
every other sidecar in the capsule.
"""

from __future__ import annotations

from pathlib import Path

from novafabric.trust.provenance.c2pa_bind import (
    SIDECAR_SUFFIX,
    build_facet,
    discover_sidecar_manifests,
)
from trust._provenance_fixtures import IMAGE_BYTES, IMAGE_HASH, a_capsule, a_manifest

DEEP = "[" * 200_000  # far past the decoder's recursion limit, far under 16 MiB


def _with_deep_sidecar(tmp_path: Path) -> Path:
    capsule = a_capsule(tmp_path, blob=IMAGE_BYTES, sidecar=a_manifest())
    (capsule / "outputs" / f"{'cd' * 32}{SIDECAR_SUFFIX}").write_text(DEEP)
    return capsule


def test_discovery_skips_a_too_deep_sidecar_and_keeps_the_good_one(tmp_path: Path) -> None:
    found = discover_sidecar_manifests(_with_deep_sidecar(tmp_path))
    assert set(found) == {IMAGE_HASH}


def test_build_facet_still_binds_beside_a_too_deep_sidecar(tmp_path: Path) -> None:
    facet = build_facet(_with_deep_sidecar(tmp_path))
    assert facet is not None
    assert [e.bound_content_hash for e in facet.entries] == [IMAGE_HASH]
