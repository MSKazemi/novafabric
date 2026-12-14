"""A surface that reports the replay's network count also says what it cannot see.

The count comes from Python's ``socket`` module, so a connection native code opens
itself (``grpcio``, ``uvloop``) is missing from it and the verdict can still read
``faithful``. A reader of the count must be told that where they read it.
"""

from __future__ import annotations

from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize(
    "surface",
    [
        "src/novafabric/cli/replay.py",
        "ui/dashboard/src/components/replay/modes.ts",
        "ui/dashboard/src/components/replay/ReplayViewer.tsx",
    ],
)
def test_the_surface_names_the_limit(surface: str) -> None:
    text = (_ROOT / surface).read_text(encoding="utf-8")
    assert "socket module" in text, f"{surface} reports network connections without the limit"


def test_the_shipped_dashboard_carries_the_same_text() -> None:
    bundles = (_ROOT / "src/novafabric/serve/static/_astro").glob("*.js")
    text = "".join(path.read_text(encoding="utf-8") for path in bundles)
    assert text.count("socket module") >= 2, "rebuild the bundle: npm run build:dashboard"


def test_the_cli_says_it_in_its_help_and_in_its_result() -> None:
    source = (_ROOT / "src/novafabric/cli/replay.py").read_text(encoding="utf-8")
    assert source.count("socket module") >= 1 and source.count("Python sockets only") >= 1
