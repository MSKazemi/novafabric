"""JSONL records holding U+2028, time-travel on an unknown ref, asset-to-asset PROV-O."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from novafabric._lines import split_lines
from novafabric.lineage._facets import facets_from_tool_calls
from novafabric.lineage._store import LineageStore
from novafabric.lineage._types import LineageEdge
from novafabric.lineage._writer import _source_records
from novafabric.serve.app import _file_response, create_app

_SEPARATORS = "\u2028\u2029\x85"


@pytest.mark.parametrize("newline", ["\n", "\r\n", "\r"])
def test_split_lines_ends_a_line_only_at_cr_and_lf(newline: str) -> None:
    text = f"a{_SEPARATORS}b{newline}{newline}c"

    assert split_lines(text) == [f"a{_SEPARATORS}b", "", "c"]
    assert "".join(split_lines(text, keepends=True)) == text
    assert split_lines("") == []
    assert split_lines(f"a{newline}") == ["a"]


def test_capture_keeps_a_record_holding_u2028() -> None:
    record = {"tool_name": f"a{_SEPARATORS}b"}
    text = json.dumps(record, ensure_ascii=False) + "\n{torn\n"

    assert _source_records(text, "tool-calls.jsonl", "r1") == [record]


def test_facets_are_read_from_a_record_holding_u2028(tmp_path: Path) -> None:
    record = {"arguments": {"sql": "SELECT a FROM t", "note": _SEPARATORS}}
    (tmp_path / "tool-calls.jsonl").write_text(
        json.dumps(record, ensure_ascii=False) + "\n", encoding="utf-8"
    )

    assert [f.table for f in facets_from_tool_calls(tmp_path)] == ["t"]


def test_the_file_view_keeps_a_record_holding_u2028_and_refuses_a_torn_one(
    tmp_path: Path,
) -> None:
    record = {"ref": f"a{_SEPARATORS}b"}
    path = tmp_path / "lineage.jsonl"
    path.write_text(json.dumps(record, ensure_ascii=False) + "\n", encoding="utf-8")

    with path.open("rb") as handle:
        assert _file_response(path.name, handle, 4096)["lines"] == [record]
    path.write_text("{torn\n", encoding="utf-8")
    with path.open("rb") as handle, pytest.raises(HTTPException) as refused:
        _file_response(path.name, handle, 4096)
    assert refused.value.status_code == 422


def _time_travel(tmp_path: Path, ref: str) -> dict[str, Any]:
    db = tmp_path / "registry.db"
    LineageStore(db_path=db).insert_edge(
        LineageEdge(
            edge_type="derived_from",
            source={"kind": "asset", "registry": "local", "asset_ref": "m@v1"},
            target={"kind": "asset", "registry": "local", "asset_ref": "d@v1"},
            confidence="observed",
            capsule_run_id="r1",
        )
    )
    client = TestClient(create_app(token="t", capsule_dir=tmp_path, db_path=db))
    response = client.get(
        f"/api/lineage/time-travel/{ref}",
        params={"at": "2027-01-01T00:00:00Z"},
        headers={"host": "127.0.0.1:4321", "Authorization": "Bearer t"},
    )
    assert response.status_code == 200
    body: dict[str, Any] = response.json()
    return body


def test_time_travel_api_resolves_a_bare_asset_ref(tmp_path: Path) -> None:
    body = _time_travel(tmp_path, "m@v1")

    assert body["known"] is True
    assert [row["source_ref"] for row in body["ancestors"]] == ["local:m@v1"]


def test_time_travel_api_says_a_ref_is_unknown(tmp_path: Path) -> None:
    body = _time_travel(tmp_path, "nope@v1")

    assert body["known"] is False
    assert body["ancestors"] == []


def _lineage_line(target: str, created_at: str) -> str:
    return json.dumps(
        {
            "edge_type": "derived_from",
            "source": {"kind": "asset", "ref": "local:a@1"},
            "target": {"kind": "asset", "ref": target},
            "capsule_run_id": "r1",
            "created_at": created_at,
        }
    )


@pytest.mark.parametrize(
    ("second_time", "conforms"),
    [("2026-01-01T00:00:01Z", True), ("yesterday", False)],
)
def test_asset_to_asset_edges_validate(
    tmp_path: Path, second_time: str, conforms: bool
) -> None:
    pytest.importorskip("pyshacl")
    from novafabric.kg.spkg.provo_mapping import capsule_lineage_to_provo, validate_provo

    (tmp_path / "lineage.jsonl").write_text(
        _lineage_line("local:b@1", "2026-01-01T00:00:00Z")
        + "\n"
        + _lineage_line("local:c@1", second_time)
        + "\n",
        encoding="utf-8",
    )

    ok, report = validate_provo(capsule_lineage_to_provo(tmp_path))

    assert ok is conforms, report
