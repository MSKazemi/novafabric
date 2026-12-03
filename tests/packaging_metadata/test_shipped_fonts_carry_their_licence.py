"""Every font ``nova serve`` ships has its licence text in the same directory.

The dashboard (``_astro/``) and the topology viewer (``topology/assets/``) bundle
fonts licensed under the SIL Open Font License 1.1, which asks that the licence
travel with the font files. The build writes ``<family>-OFL.txt`` beside them
(``ui/dashboard/scripts/copy-dashboard.mjs``, ``packages/nova-dashboard/vite.config.ts``).
"""

from __future__ import annotations

import importlib.resources
from pathlib import Path

import pytest

STATIC = Path(str(importlib.resources.files("novafabric") / "serve" / "static"))
FONT_SUFFIXES = {".woff", ".woff2", ".ttf", ".otf"}
LICENCE_SUFFIX = "-OFL.txt"


def _fonts() -> list[Path]:
    if not STATIC.is_dir():
        pytest.skip("dashboard bundle not built in this checkout")
    return sorted(p for p in STATIC.rglob("*") if p.suffix in FONT_SUFFIXES)


def test_the_bundle_ships_fonts_in_both_apps() -> None:
    dirs = {p.parent.relative_to(STATIC).as_posix() for p in _fonts()}
    assert {"_astro", "topology/assets"} <= dirs, dirs


def test_every_shipped_font_has_its_licence_beside_it() -> None:
    missing: list[str] = []
    for font in _fonts():
        families = [p.name[: -len(LICENCE_SUFFIX)] for p in font.parent.glob(f"*{LICENCE_SUFFIX}")]
        if not any(font.name.startswith(family + "-") for family in families):
            missing.append(font.relative_to(STATIC).as_posix())
    assert missing == [], "fonts shipped without a <family>-OFL.txt beside them"


def test_each_licence_file_is_the_ofl_text() -> None:
    licences = sorted(STATIC.rglob(f"*{LICENCE_SUFFIX}"))
    assert licences, "no font licence shipped"
    for path in licences:
        text = path.read_text(encoding="utf-8")
        assert "SIL OPEN FONT LICENSE Version 1.1" in text, path
        assert "Copyright" in text, path
