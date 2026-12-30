"""``serve/static-manifest.json`` names exactly the dashboard files the wheel ships.

The build writes it (``ui/dashboard/scripts/static-manifest.mjs``), and the wheel smoke
compares it with the installed files, so a wheel whose pages are not the built ones fails.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SERVE = REPO / "src/novafabric/serve"
MANIFEST = SERVE / "static-manifest.json"
REBUILD = "Run `node ui/dashboard/scripts/static-manifest.mjs` and commit the result."


def _manifest() -> dict[str, dict[str, object]]:
    document = json.loads(MANIFEST.read_text(encoding="utf-8"))
    assert document["format_version"] == 1
    return document["files"]


def test_the_manifest_lists_every_static_file_and_no_other() -> None:
    static = SERVE / "static"
    on_disk = {p.relative_to(static).as_posix() for p in static.rglob("*") if p.is_file()}

    listed = set(_manifest())

    assert listed == on_disk, (
        f"not listed: {sorted(on_disk - listed)}; listed but absent: {sorted(listed - on_disk)}. "
        + REBUILD
    )
    # Both bundles the wheel serves are in it.
    assert any(name.startswith("topology/") for name in listed)
    assert "dashboard/index.html" in listed


def test_every_listed_size_and_digest_is_the_files_own() -> None:
    for name, entry in _manifest().items():
        body = (SERVE / "static" / name).read_bytes()
        assert entry == {"size": len(body), "sha256": hashlib.sha256(body).hexdigest()}, (
            f"{name}: {REBUILD}"
        )
