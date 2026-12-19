"""The dashboard's schema copies are the packaged ones, byte for meaning.

``src/novafabric/schemas/`` ships in the wheel and ``ui/dashboard/src/data/schemas/`` is the
copy the dashboard bundles. A change to one that does not reach the other is silent: nothing
fails, and the two then describe different contracts. The root ``schemas/`` directory is
the authored copy; for most files it is deliberately the spec version (its own ``$id`` and
``schema_version``) and so is not compared, except for the files listed below, which are
kept identical in all three places.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[2]
_ROOT = _REPO / "schemas"
_PACKAGED = _REPO / "src" / "novafabric" / "schemas"
_DASHBOARD = _REPO / "ui" / "dashboard" / "src" / "data" / "schemas"

#: Schemas that must be equal in all three directories. Add a name here when a schema is
#: copied to all three and is meant to stay that way.
_IDENTICAL_IN_ALL_THREE = ("replay-result.schema.json",)


def _names(directory: Path) -> set[str]:
    return {p.name for p in directory.glob("*.schema.json")}


def _load(path: Path) -> object:
    return json.loads(path.read_text(encoding="utf-8"))


def test_there_are_copies_to_compare() -> None:
    """Guard the guard: the comparison below is not over an empty set."""
    assert len(_names(_PACKAGED) & _names(_DASHBOARD)) >= 10


@pytest.mark.parametrize("name", sorted(_names(_PACKAGED) & _names(_DASHBOARD)))
def test_the_dashboard_copy_equals_the_packaged_copy(name: str) -> None:
    assert _load(_DASHBOARD / name) == _load(_PACKAGED / name), (
        f"{name} differs between src/novafabric/schemas and ui/dashboard/src/data/schemas: "
        "change both"
    )


@pytest.mark.parametrize("name", _IDENTICAL_IN_ALL_THREE)
def test_the_files_kept_identical_are_equal_in_all_three(name: str) -> None:
    packaged = _load(_PACKAGED / name)
    assert _load(_ROOT / name) == packaged, f"{name}: schemas/ differs from the packaged copy"
    assert _load(_DASHBOARD / name) == packaged, f"{name}: the dashboard copy differs"
