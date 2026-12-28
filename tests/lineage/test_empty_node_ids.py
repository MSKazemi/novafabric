"""An empty id names no node, so it must never become one.

Lineage nodes are keyed on ``(kind, ref)``. Every endpoint with an empty ref was
the same node, and a traversal walked through it from one run to unrelated ones.
"""

from __future__ import annotations

import asyncio
import io
import json
import sqlite3
import zipfile
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from novafabric.evidence_fabric._event_fields import missing_required_fields
from novafabric.lineage._importer import index_capsule_lineage
from novafabric.lineage._store import LineageStore
from novafabric.lineage._types import (
    EmptyLineageIdentityError,
    LineageEdge,
    node_from_edge_dict,
    node_id_for,
)
from novafabric.lineage.analytics.root_cause import rank_root_causes
from novafabric.lineage.consumer import LineageConsumer
from novafabric.lineage.migration import kit
from novafabric.registry.service import register_asset
from novafabric.spec.validator import validate_spec

_ABSENT = object()


def _event(event_type: str, **fields: Any) -> dict[str, Any]:
    event = {"event_id": "e1", "event_type": event_type, **fields}
    return {k: v for k, v in event.items() if v is not _ABSENT}


def _consume(
    tmp_path: Path, *events: dict[str, Any]
) -> tuple[LineageConsumer, list[dict[str, Any]]]:
    consumer = LineageConsumer(kuzu_path=str(tmp_path / "graph.kuzu"))
    return consumer, asyncio.run(consumer.run_once(list(events)))


# ── NATS lineage consumer ────────────────────────────────────────────────


@pytest.mark.parametrize("event_type", ["ArtifactProduced", "ArtifactConsumed"])
@pytest.mark.parametrize(
    "fields",
    [
        {"run_id": "r", "artifact_id": _ABSENT},
        {"run_id": "r", "artifact_id": ""},
        {"run_id": "r", "artifact_id": None},
        {"run_id": _ABSENT, "artifact_id": "a"},
        {"run_id": "", "artifact_id": "a"},
    ],
    ids=["no-artifact", "empty-artifact", "null-artifact", "no-run", "empty-run"],
)
def test_an_artifact_event_without_an_id_is_malformed(
    tmp_path: Path, event_type: str, fields: dict[str, Any]
) -> None:
    consumer, edges = _consume(tmp_path, _event(event_type, **fields))

    assert edges == []
    assert consumer.malformed_events == 1


@pytest.mark.parametrize(
    "fields",
    [
        {"run_id": "child", "parent_run_id": ""},
        {"run_id": "", "parent_run_id": "parent"},
        {"run_id": _ABSENT, "parent_run_id": "parent"},
    ],
    ids=["empty-parent", "empty-run", "no-run"],
)
def test_a_run_started_event_with_an_empty_id_is_malformed(
    tmp_path: Path, fields: dict[str, Any]
) -> None:
    consumer, edges = _consume(tmp_path, _event("RunStarted", **fields))

    assert edges == []
    assert consumer.malformed_events == 1


@pytest.mark.parametrize("parent", [None, _ABSENT], ids=["null", "absent"])
def test_a_root_run_is_not_malformed(tmp_path: Path, parent: Any) -> None:
    consumer, edges = _consume(
        tmp_path, _event("RunStarted", run_id="root", parent_run_id=parent)
    )

    assert edges == []
    assert consumer.malformed_events == 0


def test_events_with_an_empty_event_id_are_not_duplicates_of_each_other(
    tmp_path: Path,
) -> None:
    consumer, edges = _consume(
        tmp_path,
        _event("ArtifactProduced", event_id="", run_id="run-a", artifact_id="a"),
        _event("ArtifactProduced", event_id="", run_id="run-b", artifact_id="b"),
    )

    assert [(e["src"], e["dst"]) for e in edges] == [("run-a", "a"), ("run-b", "b")]
    assert consumer.conflicting_duplicates == 0


# ── Evidence Fabric consumers ────────────────────────────────────────────


@pytest.mark.parametrize("field", ["from_ref", "to_ref"])
def test_an_edge_event_with_an_empty_endpoint_is_missing_that_field(field: str) -> None:
    edge = {"event_type": "lineage_edge", "from_ref": "a", "to_ref": "b", "edge_type": "t"}

    assert missing_required_fields({**edge, field: ""}) == [field]


# ── Lineage stores ───────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "node",
    [
        {"kind": "run"},
        {"kind": "run", "run_id": ""},
        {"kind": "run", "run_id": None},
        {"kind": "asset", "registry": "local"},
        {"kind": "asset", "asset_ref": ""},
        {"kind": "artifact"},
        {"kind": "artifact", "artifact_ref": {"capsule_run_id": "r", "path": ""}},
        {"kind": "external"},
        {"kind": "external", "ref": ""},
        {},
        {"kind": ""},
        {"run_id": "r1"},
    ],
)
def test_an_endpoint_without_an_id_is_no_node(node: dict[str, Any]) -> None:
    with pytest.raises(EmptyLineageIdentityError):
        node_from_edge_dict(node)


@pytest.mark.parametrize(
    ("node", "ref"),
    [
        ({"kind": "run", "ref": "r1"}, "r1"),
        ({"kind": "asset", "ref": "local:m@1"}, "local:m@1"),
        ({"kind": "artifact", "ref": "artifact:r1:out.txt"}, "artifact:r1:out.txt"),
        ({"ref": "x"}, "x"),
    ],
)
def test_an_endpoint_named_only_by_its_ref_keeps_it(node: dict[str, Any], ref: str) -> None:
    assert node_from_edge_dict(node).ref == ref


def test_the_store_writes_nothing_of_an_edge_with_an_empty_endpoint(tmp_path: Path) -> None:
    db = tmp_path / "registry.db"
    edge = LineageEdge(
        edge_type="consumed",
        source={"kind": "run", "run_id": "run-a"},
        target={"kind": "asset"},
        confidence="observed",
        capsule_run_id="run-a",
    )
    with LineageStore(db) as store, pytest.raises(EmptyLineageIdentityError):
        store.insert_edge(edge)

    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM lineage_nodes").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM lineage_edges").fetchone()[0] == 0


@pytest.mark.parametrize(
    "stored_target",
    [{"kind": "asset", "asset_ref": ""}, {"kind": "asset", "ref": "local:x@1"}],
    ids=["empty-id", "ref-only"],
)
def test_root_cause_reads_a_row_an_earlier_version_stored_without_an_id(
    tmp_path: Path, stored_target: dict[str, str]
) -> None:
    """Both were keyed on the empty asset ref, and databases still hold them."""
    db = tmp_path / "registry.db"
    run, blank = node_id_for("run", "run-a"), node_id_for("asset", "local:")
    source = {"kind": "run", "run_id": "run-a"}
    created_at = "2026-01-01T00:00:00Z"
    payload = json.dumps(
        {"source": source, "target": stored_target, "confidence": "inferred"}
    )
    with LineageStore(db) as store, store._conn as conn:
        conn.executemany(
            "INSERT INTO lineage_nodes VALUES (?, ?, ?, NULL, ?)",
            [
                (run, "run", "run-a", json.dumps(source)),
                (blank, "asset", "local:", json.dumps(stored_target)),
            ],
        )
        conn.execute(
            "INSERT INTO lineage_edges VALUES ('e-1', 'consumed', ?, ?, 'run-a', "
            "'inferred', ?, ?)",
            (run, blank, created_at, payload),
        )

    with LineageStore(db, read=True) as store:
        [suspect] = rank_root_causes(store, "run-a").suspects

    assert suspect.node_id == blank
    assert any(signal.startswith("recency") for signal in suspect.signals)
    assert any("inferred" in signal for signal in suspect.signals)


# ── Registry ─────────────────────────────────────────────────────────────


def test_an_empty_dependency_name_is_ignored_and_said(tmp_path: Path) -> None:
    spec = tmp_path / "asset.yaml"
    spec.write_text(
        'novafabric_spec_version: "1"\nasset_type: tool\nname: m\nversion: 1.0.0\n'
        "dependencies: ['', dep@1.0.0]\nspec:\n  entrypoint: /x\n"
    )
    db = tmp_path / "registry.db"
    said: list[str] = []

    register_asset(validate_spec(spec), spec, db_path=db, warn=said.append)

    assert "1 empty dependency name(s) of m@1.0.0 ignored." in said
    with sqlite3.connect(db) as conn:
        refs = {row[0] for row in conn.execute("SELECT ref FROM lineage_nodes")}
    assert refs == {"local:m@1.0.0", "local:dep@1.0.0"}


# ── Importer and migration ───────────────────────────────────────────────


def _record(source: dict[str, Any], target: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return {
        "schema_version": "0.1.0",
        "edge_id": "e-1",
        "edge_type": "produced_by",
        "source": source,
        "target": target,
        "direction": "source_to_target",
        "created_at": "2026-01-01T00:00:00Z",
        "emitter": {"name": "other-tool", "version": "1"},
        **extra,
    }


def test_the_importer_refuses_an_edge_with_an_empty_endpoint(tmp_path: Path) -> None:
    capsule = tmp_path / "r1"
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text("run_id: r1\n")
    record = _record({"kind": "run", "run_id": ""}, {"kind": "run", "run_id": "r1"})
    (capsule / "lineage.jsonl").write_text(json.dumps(record) + "\n")

    result = index_capsule_lineage(capsule, db_path=tmp_path / "registry.db")

    assert result.invalid
    assert "has no id" in str(result.warning)


@pytest.mark.parametrize(
    "source", [{}, {"source": {}}, {"source": {"kind": ""}}], ids=["absent", "empty", "no-kind"]
)
def test_migration_keeps_no_line_without_a_source(source: dict[str, Any]) -> None:
    line = json.dumps({"edge_type": "depends_on", "target": {"kind": "run", "run_id": "b"}, **source})

    assert kit._parse_lineage_jsonl(f"{line}\n{line}\n", "r") == ([], 2)


def test_migration_skips_the_line_and_keeps_the_others() -> None:
    good = _record({"kind": "run", "run_id": "a"}, {"kind": "run", "run_id": "b"})
    bad = _record({"kind": "run", "run_id": ""}, {"kind": "run", "run_id": "b"}, edge_id="e-2")

    edges, skipped = kit._parse_lineage_jsonl(f"{json.dumps(good)}\n{json.dumps(bad)}\n", "r")

    assert ([e.edge_id for e in edges], skipped) == (["e-1"], 1)


@pytest.mark.parametrize("extra", [{}, {"capsule_run_id": ""}], ids=["absent", "empty"])
def test_migrated_artifacts_of_two_runs_stay_two_nodes(extra: dict[str, str]) -> None:
    record = json.dumps(
        _record(
            {"kind": "artifact", "artifact_ref": {"path": "out.txt"}},
            {"kind": "run", "run_id": "x"},
            **extra,
        )
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("lineage.jsonl", record + "\n")

    refs = {
        node_from_edge_dict(kit._edges_from_capsule_bytes(buf.getvalue(), run)[0].source).ref
        for run in ("run-a", "run-b")
    }

    assert refs == {"artifact:run-a:out.txt", "artifact:run-b:out.txt"}


def test_a_parquet_migration_with_an_empty_endpoint_writes_nothing(tmp_path: Path) -> None:
    pa = pytest.importorskip("pyarrow")
    pq = pytest.importorskip("pyarrow.parquet")
    row = {
        "edge_id": "e-1",
        "edge_type": "replayed_from",
        "source_run_id": "a",
        "target_run_id": "b",
        "source_node": json.dumps({"kind": "run"}),
        "target_node": json.dumps({"kind": "run", "run_id": "b"}),
    }
    path = tmp_path / "edges.parquet"
    pq.write_table(pa.Table.from_pylist([row]), str(path))
    target = MagicMock()

    with pytest.warns(DeprecationWarning), pytest.raises(ValueError, match="nothing was written"):
        kit.migrate(path, target, commit=True)

    target.insert.assert_not_called()
