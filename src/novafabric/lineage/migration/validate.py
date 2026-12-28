"""E-2: Divergence checker comparing two AbstractLineageStore instances."""

from __future__ import annotations

import json
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from novafabric.lineage._types import (
    EDGE_RECORD_KEYS,
    LineageEdge,
    endpoint_column,
    node_from_edge_dict,
    with_artifact_run,
)
from novafabric.lineage.store import AbstractLineageStore


@dataclass
class DivergenceReport:
    """Single query divergence between source and target stores."""

    run_id: str
    query_type: str  # "provenance" | "blast_radius" | "replay_chain"
    source_count: int
    target_count: int
    is_diverged: bool
    #: ``(kind, ref)`` identities the source returned and the target did not, and the
    #: reverse; at most :data:`MAX_LISTED` each. Counts alone hid a target holding
    #: different nodes (review replay-lineage-registry-18).
    missing_in_target: list[tuple[str, str]] = field(default_factory=list)
    unexpected_in_target: list[tuple[str, str]] = field(default_factory=list)


#: Identities listed per side in a divergence report.
MAX_LISTED = 20


def _identities(rows: Any) -> set[tuple[str, str]]:
    """The ``(kind, ref)`` set of the rows a query returned (row order is not identity)."""
    return {(str(r.get("kind", "")), str(r.get("ref", ""))) for r in rows}


def validate_stores(
    source: AbstractLineageStore,
    target: AbstractLineageStore,
    run_ids: list[str],
    max_depth: int = 5,
) -> list[DivergenceReport]:
    """Run provenance+blast_radius+replay_chain on both stores, return divergence list."""
    reports: list[DivergenceReport] = []

    for run_id in run_ids:
        for query_type in ("provenance", "blast_radius", "replay_chain"):
            if query_type == "provenance":
                src_rows = source.provenance(run_id, max_depth)
                tgt_rows = target.provenance(run_id, max_depth)
            elif query_type == "blast_radius":
                src_rows = source.blast_radius(run_id, max_depth)
                tgt_rows = target.blast_radius(run_id, max_depth)
            else:
                src_rows = source.replay_chain(run_id)
                tgt_rows = target.replay_chain(run_id)

            src_count = len(src_rows)
            tgt_count = len(tgt_rows)
            src_ids = _identities(src_rows)
            tgt_ids = _identities(tgt_rows)
            is_diverged = src_count != tgt_count or src_ids != tgt_ids

            if is_diverged:
                reports.append(
                    DivergenceReport(
                        run_id=run_id,
                        query_type=query_type,
                        source_count=src_count,
                        target_count=tgt_count,
                        is_diverged=True,
                        missing_in_target=sorted(src_ids - tgt_ids)[:MAX_LISTED],
                        unexpected_in_target=sorted(tgt_ids - src_ids)[:MAX_LISTED],
                    )
                )

    return reports


#: Endpoints may hold more in the target than in the record that named them.
_ENDPOINTS = frozenset({"source", "target"})

#: Edges whose stored records are read, and held in memory, at one time.
RECORD_BATCH = 500


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, default=str)


def _contains(stored: Any, wanted: Any) -> bool:
    """Is every key and value of *wanted* in *stored*, at any depth?"""
    if isinstance(wanted, dict):
        return isinstance(stored, dict) and all(
            key in stored and _contains(stored[key], value) for key, value in wanted.items()
        )
    return _canonical(stored) == _canonical(wanted)


def _holds(key: str, stored: Any, wanted: Any) -> bool:
    if key not in _ENDPOINTS:
        return _canonical(stored) == _canonical(wanted)
    # The same node, and nothing the record said about it is lost or changed. The
    # importer adds keys to an endpoint, so more in *stored* is not a difference.
    return (
        isinstance(stored, dict)
        and node_from_edge_dict(stored).node_id == node_from_edge_dict(wanted).node_id
        and _contains(stored, wanted)
    )


def first_per_edge_id(
    edges: Sequence[LineageEdge], skip: Collection[str] = ()
) -> tuple[list[LineageEdge], list[str]]:
    """The edges a store keeps, the first of each ``edge_id``, and what it drops.

    The second value names each ``edge_id`` that a later record repeats with a
    difference, outside the keys in *skip*; at most :data:`MAX_LISTED` of them.
    """
    first: dict[str, LineageEdge] = {}
    differing: dict[str, set[str]] = {}
    keys = EDGE_RECORD_KEYS - set(skip)
    for edge in edges:
        kept = first.setdefault(edge.edge_id, edge)
        if kept is edge:
            continue
        mine, theirs = edge.as_dict(), kept.as_dict()
        changed = {k for k in keys if _canonical(mine.get(k)) != _canonical(theirs.get(k))}
        if changed:
            differing.setdefault(edge.edge_id, set()).update(changed)
    names = [
        f"edge_id {edge_id[:64]} repeated ({', '.join(sorted(changed))})"
        for edge_id, changed in list(differing.items())[:MAX_LISTED]
    ]
    if len(differing) > MAX_LISTED:
        names.append(f"{len(differing) - MAX_LISTED} more repeated edge_ids")
    return list(first.values()), names


def artifact_run(node: dict[str, Any]) -> str:
    """The run an artifact endpoint is attributed to; empty when it names none."""
    artifact_ref = node.get("artifact_ref")
    if node.get("kind") != "artifact" or not isinstance(artifact_ref, dict):
        return ""
    return str(artifact_ref.get("capsule_run_id") or "")


def _without_artifact_run(node: dict[str, Any]) -> dict[str, Any]:
    """*node* as it was before :func:`with_artifact_run` stamped it."""
    if not artifact_run(node):
        return node
    artifact_ref = {k: v for k, v in node["artifact_ref"].items() if k != "capsule_run_id"}
    bare = {k: v for k, v in node.items() if k != "artifact_ref"}
    return {**bare, "artifact_ref": artifact_ref} if artifact_ref else bare


def unattributed_artifacts(edges: Sequence[LineageEdge]) -> bool:
    """Is there an artifact endpoint, known by its path, that names no capsule?

    Equal paths of different runs are then one node.
    """
    for edge in edges:
        for node in (edge.source, edge.target):
            artifact_ref = node.get("artifact_ref")
            if (
                node.get("kind") == "artifact"
                and isinstance(artifact_ref, dict)
                and artifact_ref.get("path")
                and not artifact_ref.get("capsule_run_id")
            ):
                return True
    return False


#: What a migration from a capsule fills in: the line's capsule, and an artifact's.
_FILLABLE = ("capsule_run_id", "source", "target")


def _as_held(
    edge: LineageEdge,
    stored: dict[str, Any],
    filled: Collection[str],
    id_only: Collection[str],
) -> LineageEdge:
    """*edge* with what only one side could know taken from the record already stored.

    A line need not name its capsule. A migration from the capsule, and ``nova lineage
    import``, fill it in; a Parquet file cannot. *filled* are the keys that *edge*
    got that way and that no line with its ``edge_id`` states; a value some line
    states is compared. A side in *id_only* comes from a file that holds its id and not
    what kind of node it is. Everything else stays as *edge* has it, to be compared.
    """
    run_unknown = "capsule_run_id" in filled and not stored.get("capsule_run_id")
    changes: dict[str, Any] = {}
    for side in ("source", "target"):
        node, held = getattr(edge, side), stored.get(side)
        if not isinstance(held, dict):
            continue
        if side in id_only:
            ids = (endpoint_column(held), endpoint_column(_without_artifact_run(held)))
            if node.get("run_id") in ids:
                changes[side] = held
        elif not edge.capsule_run_id:
            changes[side] = with_artifact_run(node, artifact_run(held))
        elif (
            run_unknown
            and side in filled
            and not artifact_run(held)
            and artifact_run(node) == edge.capsule_run_id
        ):
            changes[side] = _without_artifact_run(node)
    if not edge.capsule_run_id or run_unknown:
        changes["capsule_run_id"] = str(stored.get("capsule_run_id") or "")
    return replace(edge, **changes)


def against_target(
    edges: Sequence[LineageEdge],
    target: AbstractLineageStore,
    *,
    stated: Mapping[str, Collection[str]] | None = None,
    id_only: Collection[str] = (),
) -> tuple[list[LineageEdge], set[str]]:
    """``(edges, held)``: what *target* holds already, read before anything is written.

    *held* are the ``edge_id`` values in the store. Writing such an edge again would
    keep the stored one and only add this one's nodes, which no edge then uses. Each
    held edge is returned as :func:`_as_held` reads it. *stated* is given for edges
    read from a capsule, where the rest was filled in from the capsule: for each of
    ``capsule_run_id``, ``source`` and ``target``, the ``edge_id`` values for which a
    line states the capsule itself. A target that cannot give records back holds
    nothing as far as this can tell.
    """
    result: list[LineageEdge] = []
    held: set[str] = set()
    for start in range(0, len(edges), RECORD_BATCH):
        batch = edges[start : start + RECORD_BATCH]
        records = target.edge_records([edge.edge_id for edge in batch])
        if records is None:
            return list(edges), set()
        for edge in batch:
            stored = records.get(edge.edge_id)
            if stored is not None:
                held.add(edge.edge_id)
                filled = () if stated is None else tuple(
                    key for key in _FILLABLE if edge.edge_id not in stated.get(key, ())
                )
                edge = _as_held(edge, stored, filled, id_only)
            result.append(edge)
    return result, held


def differing_edge_records(
    edges: Sequence[LineageEdge],
    target: AbstractLineageStore,
    skip: Collection[str] = (),
) -> list[str]:
    """One line for each of *edges* that *target* does not hold as it is.

    The queries of :func:`validate_stores` see only which nodes are connected, so a
    record that lost its facets or evidence passes them. *edges* hold one record per
    ``edge_id`` (:func:`first_per_edge_id`), as :func:`against_target` returned them.
    Keys in *skip* are not compared: the source did not have them. A target that cannot
    give records back (``edge_records`` is None) yields nothing; the caller reports that
    instead.
    """
    keys = sorted(EDGE_RECORD_KEYS - set(skip))
    differences: list[str] = []
    for start in range(0, len(edges), RECORD_BATCH):
        batch = edges[start : start + RECORD_BATCH]
        records = target.edge_records([edge.edge_id for edge in batch])
        if records is None:
            break
        for edge in batch:
            stored = records.get(edge.edge_id)
            if stored is None:
                differences.append(f"{edge.edge_id}: missing")
                continue
            wanted = edge.as_dict()
            differing = [
                key for key in keys if not _holds(key, stored.get(key), wanted.get(key))
            ]
            if differing:
                differences.append(f"{edge.edge_id}: {', '.join(differing)}")
    return differences
