"""The console draws and names every relationship the lineage store can hold.

Five types had no colour and no label, so their edges were drawn without a type.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from novafabric.lineage._types import LINEAGE_EDGE_TYPES

_LINEAGE_TS = Path(__file__).parents[2] / "ui" / "dashboard" / "src" / "lib" / "lineage.ts"


def _table(name: str) -> dict[str, str]:
    text = _LINEAGE_TS.read_text(encoding="utf-8")
    block = re.search(rf"export const {name}\b[^=]*= \{{(.*?)\n\}};", text, re.DOTALL)
    assert block, f"{name} is not in {_LINEAGE_TS.name}"
    return dict(re.findall(r"^\s*(\w+): '([^']*)',$", block.group(1), re.MULTILINE))


@pytest.mark.parametrize("name", ["EDGE_TYPE_COLOR", "EDGE_TYPE_LABEL"])
def test_every_stored_edge_type_has_an_entry(name: str) -> None:
    assert set(_table(name)) == set(LINEAGE_EDGE_TYPES)


def test_the_drawn_label_is_the_recorded_type() -> None:
    """An arrow from an artifact to a run labelled "produced" says the reverse."""
    assert all(label == kind for kind, label in _table("EDGE_TYPE_LABEL").items())
