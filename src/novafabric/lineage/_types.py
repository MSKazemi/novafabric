from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from novafabric.capsule.schema import EdgeType
from novafabric.capture._ulid import new_ulid

#: Edge types the in-force ``lineage.jsonl`` schema accepts
#: (``src/novafabric/schemas/lineage-edge.schema.json`` ``edge_type.enum``), i.e. what
#: ``nova capture``'s lineage writer emits and ``nova lineage import`` indexes:
#: ``consumed`` (run -> asset), ``produced_by`` (artifact -> run), ``replayed_from``,
#: and the registry's ``depends_on``. Kept as a literal so no module reads a file at
#: import time; ``tests/test_cli_lineage_capture_edge_types.py`` pins it to the schema.
IN_FORCE_SCHEMA_EDGE_TYPES: frozenset[str] = frozenset(
    {
        "consumed",
        "produced_by",
        "replayed_from",
        "derived_from",
        "evaluated_by",
        "attested_by",
        "depends_on",
        "migration_source",
    }
)

#: Every edge type the lineage store can hold: the in-force schema vocabulary above
#: plus the typed :class:`~novafabric.capsule.schema.EdgeType` vocabulary (hierarchy,
#: sessions, memory provenance). The single allow-list for ``--edge-type`` filters (M15).
LINEAGE_EDGE_TYPES: frozenset[str] = IN_FORCE_SCHEMA_EDGE_TYPES | frozenset(
    e.value for e in EdgeType
)


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def default_emitter() -> dict[str, str]:
    """The emitter block for edges this NovaFabric writes: the installed version (L7)."""
    from novafabric import __version__  # noqa: PLC0415 — package root, no cycle at call time

    return {"name": "novafabric", "version": __version__}


#: The keys of a ``lineage.jsonl`` record that a :class:`LineageEdge` holds.
EDGE_RECORD_KEYS: frozenset[str] = frozenset(
    {
        "capsule_run_id",
        "confidence",
        "created_at",
        "direction",
        "edge_id",
        "edge_type",
        "emitter",
        "evidence_refs",
        "facets",
        "schema_version",
        "source",
        "target",
    }
)


#: The confidence of a record that states none; the importer and both migrations agree.
DEFAULT_CONFIDENCE = "observed"


def unknown_emitter() -> dict[str, str]:
    """The emitter of a record that names none: this version did not write it."""
    return {"name": "novafabric", "version": "unknown"}


def edge_record_from_payload(payload: str) -> dict[str, Any]:
    """A stored edge payload as a record; empty when it cannot be read."""
    try:
        record = json.loads(payload)
    except (ValueError, RecursionError):
        return {}
    return record if isinstance(record, dict) else {}


def node_id_for(kind: str, ref: str) -> str:
    return hashlib.sha256(f"{kind}:{ref}".encode()).hexdigest()[:26]


def node_ref_for_run(run_id: str) -> str:
    return run_id


def node_ref_for_asset(registry: str, asset_ref: str) -> str:
    return f"{registry}:{asset_ref}"


def node_ref_for_artifact(capsule_run_id: str, path: str) -> str:
    return f"artifact:{capsule_run_id}:{path}"


def _consumed_key(
    run_id: str,
    source: dict[str, Any],
    target: dict[str, Any],
    facets: dict[str, Any] | None,
) -> str:
    """What makes two ``consumed`` edges the same fact.

    The status at consumption is part of it: one run that read an asset both while
    it was approved and after it was revoked records two facts, not one.
    """
    return json.dumps(
        [
            run_id,
            node_from_edge_dict(source).node_id,
            node_from_edge_dict(target).node_id,
            (facets or {}).get("status_at_consumption"),
        ],
        default=str,
    )


def consumed_edge_id(
    run_id: str,
    source: dict[str, Any],
    target: dict[str, Any],
    facets: dict[str, Any] | None = None,
) -> str:
    """The ``edge_id`` of a ``consumed`` edge, derived from the fact it records.

    Every backend deduplicates on ``edge_id``, so writing the same consumption
    again adds nothing.
    """
    key = _consumed_key(run_id, source, target, facets)
    return hashlib.sha256(f"consumed:{key}".encode()).hexdigest()[:26]


def unique_consumed(
    edges: list[LineageEdge],
    on_repeat: Callable[[LineageEdge, LineageEdge], None] | None = None,
) -> list[LineageEdge]:
    """*edges* without repeated ``consumed`` facts; the first of each is kept.

    For ``lineage.jsonl`` files written with a random ``edge_id`` per repeated input.
    *on_repeat* is told ``(kept, dropped)`` for each repeat.
    """
    first: dict[str, LineageEdge] = {}
    kept: list[LineageEdge] = []
    for edge in edges:
        if edge.edge_type == "consumed":
            key = _consumed_key(edge.capsule_run_id, edge.source, edge.target, edge.facets)
            earlier = first.setdefault(key, edge)
            if earlier is not edge:
                if on_repeat is not None:
                    on_repeat(earlier, edge)
                continue
        kept.append(edge)
    return kept


@dataclass
class LineageNode:
    node_id: str
    kind: str
    ref: str
    first_seen_capsule_run_id: str | None
    payload: dict[str, Any]


class EmptyLineageIdentityError(ValueError):
    """An edge endpoint names no node, so no store may write it.

    Nodes are keyed on ``(kind, ref)``: all endpoints with an empty ref are one node,
    and a traversal walks through it from one run to unrelated ones.
    """


def _identity_value(kind: object, node_dict: dict[str, Any]) -> Any:
    """The field that names a ``run``, ``asset`` or ``artifact`` endpoint."""
    if kind == "run":
        return node_dict.get("run_id")
    if kind == "asset":
        return node_dict.get("asset_ref")
    artifact_ref = node_dict.get("artifact_ref")
    return artifact_ref.get("path") if isinstance(artifact_ref, dict) else None


def require_node_identity(node_dict: dict[str, Any]) -> None:
    """Refuse an endpoint that names no node.

    Raises:
        EmptyLineageIdentityError: a run, asset or artifact without its id and without
            a ``ref``; an empty ``ref``; an id or ``ref`` that is a list or an object;
            nothing beside the ``kind``; or neither a ``kind`` nor a ``ref``.
    """
    kind = node_dict.get("kind", "")
    empty = (None, "")
    ids = [node_dict.get("ref")]
    if kind in ("run", "asset", "artifact"):
        ids.append(_identity_value(kind, node_dict))
    if any(isinstance(value, (dict, list)) for value in ids):
        raise EmptyLineageIdentityError(
            f"a lineage edge endpoint of kind {kind!r} has an id that is not text"
        )
    if kind in ("run", "asset", "artifact"):
        named = (
            _identity_value(kind, node_dict) not in empty or node_dict.get("ref") not in empty
        )
    elif "ref" in node_dict:
        named = node_dict["ref"] not in empty
    else:
        # Without a kind, two sourceless lines were both "{}": one node.
        named = bool(kind) and any(v not in empty for k, v in node_dict.items() if k != "kind")
    if not named:
        raise EmptyLineageIdentityError(f"a lineage edge endpoint of kind {kind!r} has no id")


def with_artifact_run(node_dict: dict[str, Any], capsule_run_id: str) -> dict[str, Any]:
    """*node_dict*, an artifact endpoint stamped with the capsule it belongs to.

    An artifact ref without its own ``capsule_run_id`` belongs to the capsule being
    read. It is written into the endpoint itself, so the node row and the edge's
    endpoint ids — both derived by :func:`node_from_edge_dict`, the one definition of
    node identity — agree, and equal paths of two runs stay two nodes.
    """
    if node_dict.get("kind") != "artifact" or not capsule_run_id:
        return node_dict
    given = node_dict.get("artifact_ref")
    if given is not None and not isinstance(given, dict):
        return node_dict  # not an artifact ref: require_node_identity judges it
    artifact_ref = dict(given or {})
    if artifact_ref.get("capsule_run_id"):
        return node_dict
    artifact_ref["capsule_run_id"] = capsule_run_id
    return {**node_dict, "artifact_ref": artifact_ref}


def node_ref_from_edge_dict(node_dict: dict[str, Any]) -> str:
    """Return the canonical ``ref`` for a raw edge endpoint dict.

    Every backend keys its nodes on ``(kind, ref)``, so this mapping *is* node
    identity. It lived as four separate copies — SQLite, Postgres, AGE and the
    Kuzu backend each had their own — which is exactly how the Kuzu backend came
    to store an asset as a run with an empty ref (see ADR 0266).
    """
    kind = node_dict.get("kind", "")
    # An endpoint written with only its own ``ref`` is that node, not the empty one.
    if (
        kind in ("run", "asset", "artifact")
        and _identity_value(kind, node_dict) in (None, "")
        and node_dict.get("ref") not in (None, "")
    ):
        return str(node_dict["ref"])
    if kind == "run":
        return str(node_dict.get("run_id", ""))
    if kind == "asset":
        registry = node_dict.get("registry")  # an explicit null is not a registry
        return node_ref_for_asset(
            "local" if registry is None else str(registry),
            str(node_dict.get("asset_ref", "")),
        )
    if kind == "artifact":
        artifact_ref = node_dict.get("artifact_ref")
        if not isinstance(artifact_ref, dict):
            artifact_ref = {}
        return node_ref_for_artifact(
            str(artifact_ref.get("capsule_run_id") or ""),
            str(artifact_ref.get("path", "")),
        )
    return str(node_dict.get("ref", str(node_dict)))


def node_from_edge_dict(node_dict: dict[str, Any]) -> LineageNode:
    """Resolve a raw edge endpoint dict into a :class:`LineageNode`.

    The single definition of node identity shared by every backend.

    Raises:
        EmptyLineageIdentityError: the endpoint names no node.
    """
    require_node_identity(node_dict)
    kind = str(node_dict.get("kind") or "")
    ref = node_ref_from_edge_dict(node_dict)
    return LineageNode(
        node_id=node_id_for(kind, ref),
        kind=kind,
        ref=ref,
        first_seen_capsule_run_id=node_dict.get("capsule_run_id"),
        payload=node_dict,
    )


def endpoint_ref(node_dict: dict[str, Any]) -> str:
    """The ref of an edge endpoint: its own ``ref``, else the canonical one.

    A captured endpoint has no ``ref``; its identity is its ``run_id``,
    ``asset_ref`` or ``artifact_ref``.
    """
    return str(node_dict.get("ref") or node_ref_from_edge_dict(node_dict))


def endpoint_node_id(node_dict: dict[str, Any]) -> str:
    """The node id of an edge endpoint: its own ``node_id``, else derived."""
    return str(
        node_dict.get("node_id")
        or node_id_for(str(node_dict.get("kind") or ""), endpoint_ref(node_dict))
    )


def endpoint_column(node_dict: dict[str, Any]) -> str:
    """The ``source_run_id`` or ``target_run_id`` column of a Parquet row for an endpoint."""
    if node_dict.get("kind") == "run":
        run_id = node_dict.get("run_id")
        if run_id in (None, ""):
            run_id = node_dict.get("ref")  # a run endpoint may carry only its ref
        return "" if run_id is None else str(run_id)
    ref = node_dict.get("ref")
    return str(node_dict) if ref is None else str(ref)


@dataclass
class LineageEdge:
    edge_type: str
    source: dict[str, Any]
    target: dict[str, Any]
    confidence: str
    capsule_run_id: str
    schema_version: str = "0.1.0"
    edge_id: str = field(default_factory=new_ulid)
    direction: str = "source_to_target"
    created_at: str = field(default_factory=_now)
    emitter: dict[str, Any] = field(default_factory=lambda: default_emitter())
    facets: dict[str, Any] | None = None
    evidence_refs: list[str] | None = None

    def as_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "schema_version": self.schema_version,
            "edge_id": self.edge_id,
            "edge_type": self.edge_type,
            "source": self.source,
            "target": self.target,
            "direction": self.direction,
            "created_at": self.created_at,
            "emitter": self.emitter,
            "confidence": self.confidence,
            "capsule_run_id": self.capsule_run_id,
        }
        if self.facets is not None:
            d["facets"] = self.facets
        if self.evidence_refs is not None:
            d["evidence_refs"] = self.evidence_refs
        return d
