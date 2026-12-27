"""A lineage migration carries the whole edge record, or says what it could not."""

from __future__ import annotations

import io
import json
import warnings
import zipfile
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

pytest.importorskip("pyarrow")

import pyarrow.parquet as pq
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.lineage._store import LineageStore
from novafabric.lineage._types import LineageEdge
from novafabric.lineage.backends.sqlite import SqliteLineageStore
from novafabric.lineage.migration.kit import (
    MigrationDivergenceError,
    migrate,
    migrate_from_ocs,
)
from novafabric.lineage.migration.parquet_replay import edges_from_jsonl, jsonl_to_parquet
from novafabric.lineage.store import AbstractLineageStore, NodeRow

runner = CliRunner()

_OLD_FILE_DROPS = ["direction", "emitter", "facets", "evidence_refs", "uncarried"]
_DETAIL = ["direction", "emitter", "evidence_refs", "facets"]
_EVERY_DETAIL = [
    "capsule_run_id",
    "confidence",
    "created_at",
    "direction",
    "emitter",
    "evidence_refs",
    "facets",
    "schema_version",
]


def _record(**changes: Any) -> dict[str, Any]:
    record: dict[str, Any] = {
        "schema_version": "0.1.0",
        "edge_id": "e1",
        "edge_type": "consumed",
        "source": {"kind": "run", "run_id": "r1"},
        "target": {"kind": "asset", "registry": "local", "asset_ref": "m@1"},
        "direction": "target_to_source",
        "created_at": "2026-01-01T00:00:00Z",
        "emitter": {"name": "novafabric", "version": "0.10.0"},
        "confidence": "observed",
        "capsule_run_id": "r1",
        "facets": {"status_at_consumption": "archived"},
        "evidence_refs": ["assets.jsonl"],
    }
    record.update(changes)
    return {k: v for k, v in record.items() if v is not None}


def _parquet(tmp_path: Path, *records: dict[str, Any]) -> Path:
    jsonl = tmp_path / "edges.jsonl"
    jsonl.write_text("".join(json.dumps(r) + "\n" for r in records))
    return jsonl_to_parquet(jsonl, tmp_path / "edges.parquet")


def _old_parquet(tmp_path: Path, *records: dict[str, Any]) -> Path:
    """A file without the record columns, as the previous writer made it."""
    path = _parquet(tmp_path, *records)
    pq.write_table(pq.read_table(path).drop_columns(_OLD_FILE_DROPS), path)
    return path


def _migrate(source: Path, target: AbstractLineageStore, **kwargs: Any) -> dict[str, Any]:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        return migrate(source, target, **kwargs)


def _stored(db: Path) -> list[dict[str, Any]]:
    with LineageStore(db_path=db) as store:
        return [row["payload"] for row in store.all_edges()]


@pytest.mark.parametrize("facets", [{"status_at_consumption": "archived"}, {}])
def test_parquet_round_trip_keeps_the_whole_record(
    tmp_path: Path, facets: dict[str, Any]
) -> None:
    record = _record(facets=facets)
    db = tmp_path / "t.db"
    result = _migrate(_parquet(tmp_path, record), SqliteLineageStore(db_path=db), commit=True)
    assert (result["diverged"], result["not_carried"]) == (0, [])
    assert _stored(db) == [record]


def test_absent_optional_fields_stay_absent(tmp_path: Path) -> None:
    record = _record(facets=None, evidence_refs=None)
    db = tmp_path / "t.db"
    result = _migrate(_parquet(tmp_path, record), SqliteLineageStore(db_path=db), commit=True)
    assert result["not_carried"] == []
    assert _stored(db) == [record]


def test_an_edge_without_an_emitter_is_not_given_this_version(tmp_path: Path) -> None:
    db = tmp_path / "t.db"
    _migrate(_parquet(tmp_path, _record(emitter=None)), SqliteLineageStore(db_path=db),
             commit=True)
    assert _stored(db)[0]["emitter"] == {"name": "novafabric", "version": "unknown"}


@pytest.mark.parametrize("commit", [False, True])
def test_an_old_file_loads_and_names_what_it_cannot_carry(
    tmp_path: Path, commit: bool
) -> None:
    db = tmp_path / "t.db"
    result = _migrate(
        _old_parquet(tmp_path, _record()), SqliteLineageStore(db_path=db), commit=commit
    )
    assert (result["loaded"], result["diverged"]) == (1, 0)
    assert result["not_carried"] == _DETAIL
    if commit:
        assert _stored(db)[0]["emitter"] == {"name": "novafabric", "version": "unknown"}


def test_an_old_file_does_not_diverge_from_a_fuller_target(tmp_path: Path) -> None:
    db = tmp_path / "t.db"
    store = LineageStore(db_path=db)
    store.insert_edge(LineageEdge(**_record()))
    store.close()
    result = _migrate(
        _old_parquet(tmp_path, _record()), SqliteLineageStore(db_path=db), commit=True
    )
    assert result["diverged"] == 0
    assert _stored(db) == [_record()]


def test_a_target_that_kept_a_poorer_record_diverges(tmp_path: Path) -> None:
    db = tmp_path / "t.db"
    store = LineageStore(db_path=db)
    store.insert_edge(LineageEdge(**_record(facets=None, evidence_refs=None)))
    store.close()
    with pytest.raises(MigrationDivergenceError, match="e1: evidence_refs, facets"):
        _migrate(_parquet(tmp_path, _record()), SqliteLineageStore(db_path=db), commit=True)


def test_a_record_key_an_edge_cannot_hold_is_named(tmp_path: Path) -> None:
    record = _record(attributes={"k": "v"})
    result = _migrate(
        _parquet(tmp_path, record), SqliteLineageStore(db_path=tmp_path / "t.db"), commit=True
    )
    assert result["not_carried"] == ["attributes"]


@pytest.mark.parametrize(
    "changes", [{"facets": [1]}, {"evidence_refs": "a"}, {"emitter": "x"}]
)
def test_a_line_with_a_field_of_the_wrong_type_is_not_converted(
    tmp_path: Path, changes: dict[str, Any]
) -> None:
    jsonl = tmp_path / "edges.jsonl"
    jsonl.write_text(json.dumps(_record(**changes)) + "\n")
    bad: list[int] = []
    assert edges_from_jsonl(jsonl, bad_lines=bad).num_rows == 0
    assert bad == [1]


def test_a_damaged_record_column_refuses_the_file(tmp_path: Path) -> None:
    import pyarrow as pa

    path = _parquet(tmp_path, _record())
    table = pq.read_table(path)
    index = table.schema.get_field_index("facets")
    pq.write_table(table.set_column(index, "facets", pa.array(["[1]"])), path)
    target = MagicMock()
    with pytest.raises(ValueError, match="facets"):
        _migrate(path, target, commit=True)
    target.insert.assert_not_called()


@pytest.mark.parametrize(
    ("old", "word", "named"),
    [(False, "ok", ""), (True, "incomplete", "direction, emitter, evidence_refs, facets")],
)
def test_cli_does_not_call_an_incomplete_migration_ok(
    tmp_path: Path, old: bool, word: str, named: str
) -> None:
    build = _old_parquet if old else _parquet
    source = build(tmp_path, _record())
    result = runner.invoke(
        app,
        ["lineage-store", "migrate", str(source), "--db", str(tmp_path / "t.db"), "--commit"],
    )
    assert result.exit_code == 0, result.output
    assert f"{word} loaded=1 diverged=0 committed=yes" in result.output
    assert ("not carried" in result.output) is old
    assert named in " ".join(result.output.split())


class _GraphOnly(AbstractLineageStore):
    """A backend that keeps the graph and cannot give an edge record back."""

    def __init__(self, inner: AbstractLineageStore) -> None:
        self._inner = inner

    def insert(self, edge: LineageEdge) -> None:
        self._inner.insert(edge)

    def provenance(self, run_id: str, depth: int) -> list[NodeRow]:
        return self._inner.provenance(run_id, depth)

    def blast_radius(self, run_id: str, max_depth: int) -> list[NodeRow]:
        return self._inner.blast_radius(run_id, max_depth)

    def replay_chain(self, run_id: str) -> list[NodeRow]:
        return self._inner.replay_chain(run_id)


def _ocs(*records: dict[str, Any]) -> MagicMock:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("lineage.jsonl", "".join(json.dumps(r) + "\n" for r in records))
    ocs = MagicMock()
    ocs.list_capsules.return_value = ["u"]
    ocs.get_capsule.return_value = buf.getvalue()
    return ocs


@pytest.mark.parametrize("commit", [False, True])
def test_a_target_that_keeps_only_the_graph_is_reported(tmp_path: Path, commit: bool) -> None:
    target = _GraphOnly(SqliteLineageStore(db_path=tmp_path / "t.db"))
    result = migrate_from_ocs(_ocs(_record()), "t", target, run_ids=["r1"], commit=commit)
    assert result["not_carried"] == _EVERY_DETAIL


def test_capsule_lineage_reaches_sqlite_whole(tmp_path: Path) -> None:
    db = tmp_path / "t.db"
    result = migrate_from_ocs(
        _ocs(_record()), "t", SqliteLineageStore(db_path=db), run_ids=["r1"], commit=True
    )
    assert (result["diverged"], result["not_carried"]) == (0, [])
    assert _stored(db) == [_record()]


def test_capsule_lineage_names_what_it_left_behind(tmp_path: Path) -> None:
    db = tmp_path / "t.db"
    record = _record(facets=[1], emitter=None, attributes={"k": "v"})
    result = migrate_from_ocs(
        _ocs(record), "t", SqliteLineageStore(db_path=db), run_ids=["r1"], commit=True
    )
    assert result["not_carried"] == ["attributes", "facets"]
    assert _stored(db)[0]["emitter"] == {"name": "novafabric", "version": "unknown"}
