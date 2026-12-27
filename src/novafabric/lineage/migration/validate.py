"""E-2: Divergence checker comparing two AbstractLineageStore instances."""

from __future__ import annotations

import json
from collections.abc import Collection, Sequence
from dataclasses import dataclass, field
from typing import Any

from novafabric.lineage._types import EDGE_RECORD_KEYS, LineageEdge, node_from_edge_dict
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


#: Endpoints are compared as node identities: a backend or the importer may hold more
#: keys in an endpoint than the record that named it, and it is still the same node.
_ENDPOINTS = frozenset({"source", "target"})


def _comparable(key: str, value: Any) -> str:
    if key in _ENDPOINTS:
        return node_from_edge_dict(value).node_id if isinstance(value, dict) else ""
    return json.dumps(value, sort_keys=True, default=str)


def differing_edge_records(
    edges: Sequence[LineageEdge],
    target: AbstractLineageStore,
    skip: Collection[str] = (),
) -> list[str]:
    """One line for each of *edges* that *target* does not hold as it is.

    The queries of :func:`validate_stores` see only which nodes are connected, so a
    record that lost its facets or evidence passes them. Keys in *skip* are not
    compared: the source did not have them. A target that cannot give records back
    (``edge_records`` is None) yields nothing; the caller reports that instead.
    """
    records = target.edge_records(list(dict.fromkeys(e.edge_id for e in edges)))
    if records is None:
        return []
    keys = sorted(EDGE_RECORD_KEYS - set(skip))
    differences = []
    for edge in edges:
        stored = records.get(edge.edge_id)
        if stored is None:
            differences.append(f"{edge.edge_id}: missing")
            continue
        wanted = edge.as_dict()
        differing = [
            key for key in keys
            if _comparable(key, wanted.get(key)) != _comparable(key, stored.get(key))
        ]
        if differing:
            differences.append(f"{edge.edge_id}: {', '.join(differing)}")
    return differences
