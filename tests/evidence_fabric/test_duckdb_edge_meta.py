"""An edge's ``meta`` of any JSON type is stored as JSON and never fails the batch."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("duckdb")

from novafabric.evidence_fabric.duckdb_accumulator import (  # noqa: E402
    DuckDBAccumulator,
)


def _stored(meta: object) -> Any:
    edge = {"from_ref": "a", "to_ref": "b", "edge_type": "t", "tenant": "default"}
    with DuckDBAccumulator(Path(":memory:")) as acc:
        assert acc.ingest_edges([{**edge, "meta": meta}, edge]) == 2
        value = acc.export_arrow("lineage_edges").column("meta")[0].as_py()
    return None if value is None else json.loads(value)


@pytest.mark.parametrize(
    ("meta", "expected"),
    [
        ("note", "note"),
        ('{"a": 1} trailing', '{"a": 1} trailing'),
        (True, True),
        (["a"], ["a"]),
        (5, 5),
        ({"a": 1}, {"a": 1}),
        ('{"a": 1}', {"a": 1}),  # a JSON string is stored as the document
        ("", None),
        (None, None),
    ],
)
def test_meta_is_stored_as_json(meta: object, expected: object) -> None:
    assert _stored(meta) == expected
