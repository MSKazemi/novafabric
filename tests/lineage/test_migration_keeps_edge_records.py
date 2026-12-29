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
from novafabric.lineage._importer import index_capsule_lineage
from novafabric.lineage._store import LineageStore
from novafabric.lineage._types import LineageEdge
from novafabric.lineage.backends.sqlite import SqliteLineageStore
from novafabric.lineage.migration import kit, validate
from novafabric.lineage.migration.kit import (
    MigrationDivergenceError,
    migrate,
    migrate_from_ocs,
)
from novafabric.lineage.migration.parquet_replay import jsonl_to_parquet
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
def test_a_field_of_the_wrong_type_keeps_the_edge_and_is_named(
    tmp_path: Path, changes: dict[str, Any]
) -> None:
    db = tmp_path / "t.db"
    result = _migrate(
        _parquet(tmp_path, _record(**changes)), SqliteLineageStore(db_path=db), commit=True
    )
    assert (result["loaded"], result["not_carried"]) == (1, list(changes))
    assert [r["edge_id"] for r in _stored(db)] == ["e1"]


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


_REPEAT = ["edge_id e1 repeated (created_at)"]


def test_a_repeated_edge_id_keeps_the_first_record_and_is_named(tmp_path: Path) -> None:
    source = _parquet(tmp_path, _record(), _record(created_at="2026-01-02T00:00:00Z"))
    db = tmp_path / "t.db"
    for _ in ("fresh", "rerun"):
        result = _migrate(source, SqliteLineageStore(db_path=db), commit=True)
        assert (result["diverged"], result["not_carried"]) == (0, _REPEAT)
    assert _stored(db) == [_record()]


def test_two_capsules_that_repeat_an_edge_id_do_not_diverge(tmp_path: Path) -> None:
    first = _ocs(_record()).get_capsule.return_value
    second = _ocs(_record(created_at="2026-01-02T00:00:00Z")).get_capsule.return_value
    ocs = MagicMock()
    ocs.list_capsules.return_value = ["u1", "u2"]
    ocs.get_capsule.side_effect = [first, second]
    result = migrate_from_ocs(
        ocs, "t", SqliteLineageStore(db_path=tmp_path / "t.db"), run_ids=["r1"], commit=True
    )
    assert (result["diverged"], result["not_carried"]) == (0, _REPEAT)


def _asset(**changes: Any) -> dict[str, Any]:
    return {"kind": "asset", "registry": "local", "asset_ref": "m@1", **changes}


def _holding(db: Path, record: dict[str, Any]) -> SqliteLineageStore:
    store = SqliteLineageStore(db_path=db)
    store.insert(LineageEdge(**record))
    return store


@pytest.mark.parametrize("held", [{"content_hash": "sha256:aaa"}, {}])
def test_an_endpoint_value_the_target_does_not_hold_diverges(
    tmp_path: Path, held: dict[str, Any]
) -> None:
    target = _holding(tmp_path / "t.db", _record(target=_asset(**held)))
    source = _parquet(tmp_path, _record(target=_asset(content_hash="sha256:bbb")))
    with pytest.raises(MigrationDivergenceError, match="e1: target"):
        _migrate(source, target, commit=True)


def test_an_endpoint_that_holds_more_than_the_file_does_not_diverge(tmp_path: Path) -> None:
    target = _holding(tmp_path / "t.db", _record(target=_asset(content_hash="sha256:aaa")))
    result = _migrate(_parquet(tmp_path, _record()), target, commit=True)
    assert result["diverged"] == 0


@pytest.mark.parametrize("absent", ["confidence", "capsule_run_id"])
def test_a_line_without_a_field_agrees_with_what_import_stored(
    tmp_path: Path, absent: str
) -> None:
    record = _record(**{absent: None})
    capsule = tmp_path / "capsule"
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text("run_id: r1\n")
    (capsule / "lineage.jsonl").write_text(json.dumps(record) + "\n")
    db = tmp_path / "t.db"
    assert index_capsule_lineage(capsule, db_path=db).edges_indexed == 1
    target = SqliteLineageStore(db_path=db)
    assert _migrate(_parquet(tmp_path, record), target, commit=True)["diverged"] == 0
    assert migrate_from_ocs(_ocs(record), "t", target, run_ids=["r1"], commit=True)[
        "diverged"
    ] == 0


def test_stored_records_are_read_in_batches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(validate, "RECORD_BATCH", 2)
    records = [_record(edge_id=f"e{i}", source={"kind": "run", "run_id": f"r{i}"})
               for i in range(5)]
    target = SqliteLineageStore(db_path=tmp_path / "t.db")
    asked: list[int] = []
    read = target.edge_records
    monkeypatch.setattr(
        target, "edge_records", lambda ids: asked.append(len(ids)) or read(ids)
    )
    assert _migrate(_parquet(tmp_path, *records), target, commit=True)["diverged"] == 0
    # Each edge is read once before the write and once to compare after it.
    assert max(asked) == 2 and sum(asked) == 10


# ── invalid and unusual input ────────────────────────────────────────────


def _nodes(db: Path) -> list[str]:
    with LineageStore(db_path=db) as store:
        return sorted(node["ref"] for node in store.all_nodes())


def _artifact_record() -> dict[str, Any]:
    """A line that names no capsule, whose source is an artifact known by its path."""
    return _record(
        edge_type="produced_by",
        source={"kind": "artifact", "artifact_ref": {"path": "out.txt"}},
        target={"kind": "run", "run_id": "r1"},
        capsule_run_id=None,
    )


@pytest.mark.parametrize("source", ["parquet", "capsule"])
def test_a_value_that_is_not_text_is_named_and_never_stored_as_text(
    tmp_path: Path, source: str
) -> None:
    record = _record() | {"confidence": None, "created_at": ["a"], "schema_version": 2}
    db = tmp_path / "t.db"
    target = SqliteLineageStore(db_path=db)
    if source == "parquet":
        result = _migrate(_parquet(tmp_path, record), target, commit=True)
    else:
        result = migrate_from_ocs(_ocs(record), "t", target, run_ids=["r1"], commit=True)
    assert result["not_carried"] == ["confidence", "created_at", "schema_version"]
    stored = _stored(db)[0]
    assert (stored["confidence"], stored["created_at"], stored["schema_version"]) == (
        "observed",
        "",
        "0.1.0",
    )


@pytest.mark.parametrize("key", ["edge_id", "edge_type"])
def test_a_null_edge_id_or_type_refuses_the_parquet_file(tmp_path: Path, key: str) -> None:
    db = tmp_path / "t.db"
    with pytest.raises(ValueError, match=f"has no {key}"):
        _migrate(
            _parquet(tmp_path, _record() | {key: None}),
            SqliteLineageStore(db_path=db),
            commit=True,
        )
    assert _stored(db) == []


def test_a_null_registry_is_the_local_one(tmp_path: Path) -> None:
    db = tmp_path / "t.db"
    record = _record(target=_asset(registry=None))
    migrate_from_ocs(
        _ocs(record), "t", SqliteLineageStore(db_path=db), run_ids=["r1"], commit=True
    )
    assert _nodes(db) == ["local:m@1", "r1"]


@pytest.mark.parametrize("record", [_record(capsule_run_id=None), _artifact_record()])
def test_parquet_after_a_capsule_migration_does_not_diverge(
    tmp_path: Path, record: dict[str, Any]
) -> None:
    db = tmp_path / "t.db"
    target = SqliteLineageStore(db_path=db)
    migrate_from_ocs(_ocs(record), "t", target, run_ids=["r1"], commit=True)
    before = (_stored(db), _nodes(db))
    result = _migrate(_parquet(tmp_path, record), target, commit=True)
    assert (result["diverged"], result["not_carried"]) == (0, [])
    assert (_stored(db), _nodes(db)) == before


def test_parquet_names_an_artifact_it_cannot_attribute_to_a_capsule(tmp_path: Path) -> None:
    result = _migrate(
        _parquet(tmp_path, _artifact_record()),
        SqliteLineageStore(db_path=tmp_path / "t.db"),
        commit=True,
    )
    assert result["not_carried"] == ["capsule_run_id"]


def test_a_capsule_migration_after_parquet_reports_and_adds_no_node(tmp_path: Path) -> None:
    db = tmp_path / "t.db"
    target = SqliteLineageStore(db_path=db)
    _migrate(_parquet(tmp_path, _artifact_record()), target, commit=True)
    before = _nodes(db)
    result = migrate_from_ocs(
        _ocs(_artifact_record()), "t", target, run_ids=["r1"], commit=True
    )
    assert (result["diverged"], result["not_carried"]) == (0, ["capsule_run_id"])
    assert _nodes(db) == before


@pytest.mark.parametrize("source", ["parquet", "capsule"])
def test_an_empty_stored_capsule_run_id_does_not_hide_a_stated_one(
    tmp_path: Path, source: str
) -> None:
    target = SqliteLineageStore(db_path=tmp_path / "t.db")
    _migrate(_parquet(tmp_path, _record(capsule_run_id=None)), target, commit=True)
    other = _record(capsule_run_id="r2")
    with pytest.raises(MigrationDivergenceError, match="e1: capsule_run_id"):
        if source == "parquet":
            _migrate(_parquet(tmp_path, other), target, commit=True)
        else:
            migrate_from_ocs(_ocs(other), "t", target, run_ids=["r1"], commit=True)


def test_not_carried_lists_only_so_many_unknown_keys(tmp_path: Path) -> None:
    records = [
        _record(edge_id=f"e{i}", facets=[1], **{f"k{i}_{j}": 1 for j in range(20)})
        for i in range(10)
    ]
    result = _migrate(
        _parquet(tmp_path, *records), SqliteLineageStore(db_path=tmp_path / "t.db"), commit=True
    )
    names = result["not_carried"]
    assert "facets" in names and "further keys (not named)" in names
    assert len(names) <= 52


def test_a_run_endpoint_with_only_a_ref_is_carried(tmp_path: Path) -> None:
    record = _record(
        edge_type="replayed_from",
        source={"kind": "run", "ref": "r1"},
        target={"kind": "run", "ref": "r0"},
    )
    db = tmp_path / "t.db"
    result = _migrate(_parquet(tmp_path, record), SqliteLineageStore(db_path=db), commit=True)
    assert (result["diverged"], result["not_carried"]) == (0, [])
    assert _nodes(db) == ["r0", "r1"]


def _first_format(tmp_path: Path, record: dict[str, Any]) -> Path:
    """A file that says each endpoint's id and not what kind of node it is."""
    path = _old_parquet(tmp_path, record)
    pq.write_table(pq.read_table(path).drop_columns(["source_node", "target_node"]), path)
    return path


def _imported(tmp_path: Path, record: dict[str, Any]) -> Path:
    capsule = tmp_path / "capsule"
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text("run_id: r1\n")
    (capsule / "lineage.jsonl").write_text(json.dumps(record) + "\n")
    db = tmp_path / "t.db"
    assert index_capsule_lineage(capsule, db_path=db).edges_indexed == 1
    return db


def test_an_old_file_into_an_imported_database_adds_no_node(tmp_path: Path) -> None:
    db = _imported(tmp_path, _record())
    before = (_stored(db), _nodes(db))
    result = _migrate(
        _first_format(tmp_path, _record()), SqliteLineageStore(db_path=db), commit=True
    )
    assert result["diverged"] == 0
    assert {"source_node", "target_node"} <= set(result["not_carried"])
    assert (_stored(db), _nodes(db)) == before


def test_an_old_file_that_disagrees_diverges_and_adds_no_node(tmp_path: Path) -> None:
    db = _imported(tmp_path, _record())
    before = _nodes(db)
    other = _record(target=_asset(asset_ref="other@1"))
    with pytest.raises(MigrationDivergenceError):
        _migrate(_first_format(tmp_path, other), SqliteLineageStore(db_path=db), commit=True)
    assert _nodes(db) == before


@pytest.mark.parametrize("artifact_ref", ["out.txt", [1], {"path": ["a"]}])
def test_an_artifact_ref_that_names_no_path_is_refused_cleanly(
    tmp_path: Path, artifact_ref: object
) -> None:
    record = _record(source={"kind": "artifact", "artifact_ref": artifact_ref})
    db = tmp_path / "t.db"
    result = runner.invoke(
        app,
        ["lineage-store", "migrate", str(_parquet(tmp_path, record)), "--db", str(db),
         "--commit"],
    )
    assert result.exit_code == 1, result.output
    assert "nothing was written" in " ".join(result.output.split())
    assert _stored(db) == []
    capsule = migrate_from_ocs(
        _ocs(record), "t", SqliteLineageStore(db_path=db), run_ids=["r1"], commit=True
    )
    assert (capsule["loaded"], capsule["skipped_lines"]) == (0, 1)


def test_a_run_id_that_is_a_list_skips_the_line(tmp_path: Path) -> None:
    record = _record(source={"kind": "run", "run_id": ["a"]})
    result = migrate_from_ocs(
        _ocs(record), "t", SqliteLineageStore(db_path=tmp_path / "t.db"),
        run_ids=["r1"], commit=True,
    )
    assert (result["loaded"], result["skipped_lines"]) == (0, 1)


# ── what a line states, against what a migration fills in ────────────────


def _capsule(target: AbstractLineageStore, *records: dict[str, Any]) -> dict[str, Any]:
    return migrate_from_ocs(_ocs(*records), "t", target, run_ids=["r1"], commit=True)


@pytest.mark.parametrize("stated_first", [False, True])
@pytest.mark.parametrize("edge_type", ["consumed", "depends_on"])
def test_a_stated_capsule_is_compared_when_another_line_omits_it(
    tmp_path: Path, stated_first: bool, edge_type: str
) -> None:
    omitted = _record(edge_type=edge_type, capsule_run_id=None)
    lines = [_record(edge_type=edge_type), omitted]
    if not stated_first:
        lines.reverse()
    target = SqliteLineageStore(db_path=tmp_path / "t.db")
    _migrate(_parquet(tmp_path, omitted), target, commit=True)
    with pytest.raises(MigrationDivergenceError, match="e1: capsule_run_id"):
        _capsule(target, *lines)


def test_two_lines_that_both_omit_the_capsule_do_not_diverge(tmp_path: Path) -> None:
    record = _record(capsule_run_id=None)
    target = SqliteLineageStore(db_path=tmp_path / "t.db")
    _migrate(_parquet(tmp_path, record), target, commit=True)
    result = _capsule(target, record, record)
    assert (result["diverged"], result["not_carried"]) == (0, [])


def _attributed_record(run_id: str | None) -> dict[str, Any]:
    """An artifact line that names no capsule, or names it on the artifact ref only."""
    record = _artifact_record()
    if run_id is not None:
        record["source"] = {
            "kind": "artifact",
            "artifact_ref": {"path": "out.txt", "capsule_run_id": run_id},
        }
    return record


@pytest.mark.parametrize("also_omitted", [False, True])
def test_a_capsule_stated_on_the_artifact_ref_alone_is_compared(
    tmp_path: Path, also_omitted: bool
) -> None:
    target = SqliteLineageStore(db_path=tmp_path / "t.db")
    _migrate(_parquet(tmp_path, _attributed_record(None)), target, commit=True)
    lines = [_attributed_record("r1")]
    if also_omitted:
        lines.insert(0, _attributed_record(None))
    with pytest.raises(MigrationDivergenceError, match="e1: .*source"):
        _capsule(target, *lines)


def test_an_artifact_capsule_the_target_holds_does_not_diverge(tmp_path: Path) -> None:
    record = _attributed_record("r1")
    db = tmp_path / "t.db"
    target = SqliteLineageStore(db_path=db)
    _migrate(_parquet(tmp_path, record), target, commit=True)
    before = (_stored(db), _nodes(db))
    assert _capsule(target, record)["diverged"] == 0
    assert (_stored(db), _nodes(db)) == before


@pytest.mark.parametrize("first", ["parquet", "capsule"])
def test_an_empty_schema_version_is_kept_and_named_by_both_routes(
    tmp_path: Path, first: str
) -> None:
    record = _record(schema_version="")
    db = tmp_path / "t.db"
    target = SqliteLineageStore(db_path=db)
    routes = [
        lambda: _migrate(_parquet(tmp_path, record), target, commit=True),
        lambda: _capsule(target, record),
    ]
    if first == "capsule":
        routes.reverse()
    for route in routes:
        result = route()
        assert result["diverged"] == 0
        assert result["not_carried"] == [
            "schema_version (empty: not a version, kept as it is)"
        ]
    assert _stored(db)[0]["schema_version"] == ""


@pytest.mark.parametrize("field", ["confidence", "direction"])
@pytest.mark.parametrize("first", ["parquet", "capsule"])
def test_an_empty_confidence_or_direction_is_kept_and_named_by_both_routes(
    tmp_path: Path, first: str, field: str
) -> None:
    record = _record(**{field: ""})
    db = tmp_path / "t.db"
    target = SqliteLineageStore(db_path=db)
    routes = [
        lambda: _migrate(_parquet(tmp_path, record), target, commit=True),
        lambda: _capsule(target, record),
    ]
    if first == "capsule":
        routes.reverse()
    for route in routes:
        result = route()
        assert result["diverged"] == 0
        assert result["not_carried"] == [f"{field} (empty: not a {field}, kept as it is)"]
    assert _stored(db)[0][field] == ""


@pytest.mark.parametrize(("field", "default"), [
    ("confidence", "observed"), ("direction", "source_to_target"),
])
def test_an_absent_confidence_or_direction_takes_the_default_without_a_note(
    tmp_path: Path, field: str, default: str
) -> None:
    db = tmp_path / "t.db"
    result = _migrate(
        _parquet(tmp_path, _record(**{field: None})), SqliteLineageStore(db_path=db),
        commit=True,
    )
    assert (result["diverged"], result["not_carried"]) == (0, [])
    assert _stored(db)[0][field] == default


def test_an_older_file_with_an_empty_confidence_takes_the_default_and_says_so(
    tmp_path: Path,
) -> None:
    db = tmp_path / "t.db"
    result = _migrate(
        _old_parquet(tmp_path, _record(confidence="")), SqliteLineageStore(db_path=db),
        commit=True,
    )
    assert "confidence" in result["not_carried"]
    assert _stored(db)[0]["confidence"] == "observed"


@pytest.mark.parametrize("commit", [False, True])
def test_only_a_commit_collects_what_the_lines_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, commit: bool
) -> None:
    given: list[object] = []
    read = kit._read_capsule_lineage

    def spy(*args: Any, **kwargs: Any) -> Any:
        given.append(kwargs["stated"])
        return read(*args, **kwargs)

    monkeypatch.setattr(kit, "_read_capsule_lineage", spy)
    migrate_from_ocs(
        _ocs(_record()), "t", SqliteLineageStore(db_path=tmp_path / "t.db"),
        run_ids=["r1"], commit=commit,
    )
    assert (given[0] is None) is not commit


@pytest.mark.parametrize("stated_first", [False, True])
def test_a_stated_capsule_is_compared_when_its_repeated_consumption_is_dropped(
    tmp_path: Path, stated_first: bool
) -> None:
    """Two lines, two ``edge_id``s, one consumption: one is kept, with what either states."""
    omitted = _record(capsule_run_id=None)
    stated = _record(edge_id="e2")
    lines = [stated, omitted] if stated_first else [omitted, stated]
    target = SqliteLineageStore(db_path=tmp_path / "t.db")
    _migrate(_parquet(tmp_path, {**omitted, "edge_id": lines[0]["edge_id"]}), target, commit=True)
    with pytest.raises(MigrationDivergenceError, match=f"{lines[0]['edge_id']}: capsule_run_id"):
        _capsule(target, *lines)


def test_an_artifact_capsule_stated_by_a_dropped_consumption_is_compared(
    tmp_path: Path,
) -> None:
    omitted = {**_attributed_record(None), "edge_type": "consumed", "edge_id": "e1"}
    stated = {**_attributed_record("r1"), "edge_type": "consumed", "edge_id": "e2"}
    target = SqliteLineageStore(db_path=tmp_path / "t.db")
    _migrate(_parquet(tmp_path, omitted), target, commit=True)
    with pytest.raises(MigrationDivergenceError, match="e1: .*source"):
        _capsule(target, omitted, stated)


def test_two_consumptions_that_both_omit_the_capsule_are_one_without_a_divergence(
    tmp_path: Path,
) -> None:
    first = _record(capsule_run_id=None)
    second = _record(capsule_run_id=None, edge_id="e2")
    target = SqliteLineageStore(db_path=tmp_path / "t.db")
    _migrate(_parquet(tmp_path, first), target, commit=True)
    result = _capsule(target, first, second)
    assert (result["loaded"], result["diverged"], result["not_carried"]) == (1, 0, [])
