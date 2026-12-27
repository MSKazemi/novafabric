# src/novafabric/lineage/_importer.py
from __future__ import annotations

import functools
import json
import os
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from novafabric._capsule_fs import read_required_capsule_member
from novafabric.lineage._store import LineageRunHeldError, LineageStore
from novafabric.lineage._types import (
    LineageEdge,
    LineageNode,
    node_from_edge_dict,
    node_id_for,
    node_ref_for_run,
    unique_consumed,
)

_SCHEMA_PATH = Path(__file__).parent.parent / "schemas" / "lineage-edge.schema.json"


@functools.cache
def _edge_schema() -> dict[str, Any]:
    """The lineage-edge schema, read on first validation and then cached.

    Not at import: importing ``novafabric.lineage`` must do no file IO, so a
    packaging slip surfaces where the schema is used instead of as an ImportError
    for every lineage user (review replay-lineage-registry-21).
    """
    schema: dict[str, Any] = json.loads(_SCHEMA_PATH.read_text())
    return schema


def _validate_edge_record(record: dict[str, Any]) -> None:
    """Validate an edge record against the lineage-edge schema.

    ``jsonschema`` is imported here (not at module top) so that callers
    that import :mod:`._importer` but never call this function — e.g.
    capsules with no lineage edges — pay zero ``jsonschema`` import cost.
    Hot-path optimization (v0.6.8 benchmark finding): jsonschema's
    top-level import accounted for ~57 ms per orchestrator invocation.
    """
    import jsonschema  # type: ignore[import-untyped]
    jsonschema.validate(record, _edge_schema())


def _require_valid_edge(record: dict[str, Any]) -> None:
    """Validate *record*, raising :class:`ValueError` when the schema rejects it.

    ``jsonschema.ValidationError`` is not a ``ValueError``: left alone it aborts a
    whole directory import.
    """
    import jsonschema

    try:
        _validate_edge_record(record)
    except jsonschema.ValidationError as exc:
        raise ValueError(f"invalid lineage edge: {exc.message}") from exc


def _edge_from_dict(record: dict[str, Any]) -> LineageEdge:
    return LineageEdge(
        schema_version=record.get("schema_version", "0.1.0"),
        edge_id=record["edge_id"],
        edge_type=record["edge_type"],
        source=record["source"],
        target=record["target"],
        direction=record.get("direction", "source_to_target"),
        created_at=record["created_at"],
        emitter=record.get("emitter", {"name": "novafabric", "version": "unknown"}),
        confidence=record.get("confidence", "observed"),
        capsule_run_id=record.get("capsule_run_id", ""),
        facets=record.get("facets"),
        evidence_refs=record.get("evidence_refs"),
    )


def _with_artifact_run(node_dict: dict[str, Any], capsule_run_id: str) -> dict[str, Any]:
    """*node_dict*, an artifact endpoint stamped with the capsule it belongs to.

    An artifact ref without its own ``capsule_run_id`` belongs to the capsule being
    imported. It is written into the endpoint itself, so the node row and the
    edge's endpoint ids — both derived by :func:`node_from_edge_dict`, the one
    definition of node identity — agree. (The importer used to fall back to the
    capsule run while the store fell back to ``""``: the edge referenced a node
    that did not exist and failed the foreign key.)
    """
    if node_dict.get("kind") != "artifact":
        return node_dict
    artifact_ref = dict(node_dict.get("artifact_ref") or {})
    if artifact_ref.get("capsule_run_id"):
        return node_dict
    artifact_ref["capsule_run_id"] = capsule_run_id
    return {**node_dict, "artifact_ref": artifact_ref}


def _node_from_node_dict(node_dict: dict[str, Any], capsule_run_id: str) -> LineageNode:
    node = node_from_edge_dict(node_dict)
    node.first_seen_capsule_run_id = capsule_run_id
    return node


@dataclass
class ImportResult:
    capsule_run_id: str
    edges_indexed: int
    nodes_indexed: int
    skipped: bool
    warning: str | None = None
    #: The capsule's directory name.
    folder: str = ""
    #: ``capsule.yaml`` names no run, so ``capsule_run_id`` is the directory name.
    run_id_from_folder: bool = False
    #: Edges the run had in the index that this capsule does not have; they are gone.
    edges_dropped: int = 0

    @property
    def invalid(self) -> bool:
        """Skipped because the lineage could not be imported, not because there is none."""
        return self.skipped and self.warning is not None


def index_capsule_lineage(
    capsule_dir: Path,
    db_path: Path | None = None,
    *,
    run_id: str | None = None,
) -> ImportResult:
    """Index *capsule_dir*'s ``lineage.jsonl`` into the lineage store.

    The run is keyed by *run_id* when given, else by the ``run_id`` of
    ``capsule.yaml``, and by the directory name only when the manifest names none
    (``run_id_from_folder``). A directory can be renamed, copied or unpacked under
    another name; its run stays the same.
    """
    folder = capsule_dir.name
    from_folder = False
    if run_id is None:
        # Lazy: the capture path passes the run id and needs neither module.
        from novafabric._bounded_yaml import YamlLimitError  # noqa: PLC0415
        from novafabric.kg.capsule_ingest import recorded_run_id  # noqa: PLC0415

        try:
            run_id = recorded_run_id(capsule_dir)
            # A copy beside the run's own directory: that one is indexed, whatever the
            # order. A run id is only looked up as a name, never as a path.
            if (
                run_id not in (None, folder, ".", "..")
                and "/" not in str(run_id)
                and recorded_run_id(capsule_dir.parent / str(run_id)) == run_id
            ):
                why = f"a copy of {run_id}, which is in the same directory"
                return ImportResult(str(run_id), 0, 0, skipped=True, warning=why, folder=folder)
        except YamlLimitError as exc:
            return ImportResult(folder, 0, 0, skipped=True, warning=str(exc), folder=folder)
        from_folder = run_id is None
        earlier = None if from_folder else folder
    else:
        earlier = None  # captured just now: nothing was imported from it before
    try:
        result = _index(capsule_dir, run_id or folder, earlier, db_path)
    except UnicodeEncodeError:
        # A lone surrogate, which YAML and JSON can spell and SQLite cannot store. Only
        # this capsule is refused: an import goes on with the others.
        why = "its run_id or lineage holds a character that UTF-8 cannot store"
        result = ImportResult(run_id or folder, 0, 0, skipped=True, warning=why)
    result.folder = folder
    result.run_id_from_folder = from_folder
    return result


def _index(
    capsule_dir: Path, capsule_run_id: str, folder: str | None, db_path: Path | None
) -> ImportResult:
    """Index as *capsule_run_id*, replacing what an import by *folder* name stored."""
    lineage_path = capsule_dir / "lineage.jsonl"

    # Absent: nothing to index. Present but unusable (a link, FIFO, directory):
    # CapsuleRequiredFileError, never an index that reports zero edges.
    capsule_text = read_required_capsule_member(lineage_path, operation="lineage import")
    if capsule_text is None:
        return ImportResult(
            capsule_run_id=capsule_run_id,
            edges_indexed=0,
            nodes_indexed=0,
            skipped=True,
        )

    try:
        edges: list[LineageEdge] = []
        nodes_by_id: dict[str, LineageNode] = {}

        # "\n" only: the writer keeps U+2028 raw inside a string, and
        # str.splitlines would cut the record there.
        for line in capsule_text.split("\n"):
            line = line.strip()
            if not line:
                continue
            record: dict[str, Any] = json.loads(line)
            _require_valid_edge(record)
            run_id_for_node = record.get("capsule_run_id", capsule_run_id)
            record = {
                **record,
                "source": _with_artifact_run(record["source"], run_id_for_node),
                "target": _with_artifact_run(record["target"], run_id_for_node),
            }
            edge = _edge_from_dict(record)
            edges.append(edge)
            for node_dict in (record["source"], record["target"]):
                node = _node_from_node_dict(node_dict, run_id_for_node)
                nodes_by_id[node.node_id] = node

    except UnicodeEncodeError:
        raise  # a ValueError, but the caller has the plain words for it
    except (
        json.JSONDecodeError,
        KeyError,
        TypeError,
        ValueError,
        RecursionError,  # a line nested too deeply
    ) as exc:
        return ImportResult(
            capsule_run_id=capsule_run_id,
            edges_indexed=0,
            nodes_indexed=0,
            skipped=True,
            warning=str(exc),
        )

    # Always insert the run node from capsule.yaml so it is queryable even when
    # there are no edges (e.g. a run with no inputs/outputs/assets).
    run_node = LineageNode(
        node_id=node_id_for("run", node_ref_for_run(capsule_run_id)),
        kind="run",
        ref=node_ref_for_run(capsule_run_id),
        first_seen_capsule_run_id=capsule_run_id,
        payload={"kind": "run", "run_id": capsule_run_id},
    )
    nodes_by_id.setdefault(run_node.node_id, run_node)

    edges = unique_consumed(edges)
    nodes = list(nodes_by_id.values())
    store = LineageStore(db_path=db_path)
    try:
        dropped = store.replace_capsule_lineage(
            nodes=nodes, edges=edges, capsule_run_id=capsule_run_id, folder=folder
        )
    except LineageRunHeldError as exc:
        return ImportResult(
            capsule_run_id=capsule_run_id,
            edges_indexed=0,
            nodes_indexed=0,
            skipped=True,
            warning=str(exc),
        )
    except sqlite3.IntegrityError as exc:
        # Rolled back as a whole. Typically a copy of an already indexed capsule
        # under another directory name, or a repeated line.
        return ImportResult(
            capsule_run_id=capsule_run_id,
            edges_indexed=0,
            nodes_indexed=0,
            skipped=True,
            warning=f"edge_id already indexed: {exc}",
        )

    return ImportResult(
        capsule_run_id=capsule_run_id,
        edges_indexed=len(edges),
        nodes_indexed=len(nodes),
        skipped=False,
        edges_dropped=dropped,
    )


def import_capsule_dir(
    runs_dir: Path,
    db_path: Path | None = None,
) -> list[ImportResult]:
    """Index every capsule directly under *runs_dir* (each subdirectory with a ``capsule.yaml``).

    Returns one :class:`ImportResult` per capsule, in directory-name order.
    """
    results: list[ImportResult] = []
    for entry in sorted(runs_dir.iterdir()):
        # os.path: Path.exists raises on an unreadable folder before Python 3.14.
        if entry.is_dir() and os.path.exists(entry / "capsule.yaml"):
            results.append(index_capsule_lineage(entry, db_path=db_path))
    return results
