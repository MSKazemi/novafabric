# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""W3C PROV-JSON export for NovaFabric Run Capsules.

Generates W3C PROV-JSON (https://www.w3.org/TR/prov-json/) from a capsule
directory, using **two** sources:

1. ``capsule.yaml`` — the run itself. Every capsule records a ``run_id``, its
   start/finish times, the command, and a ``sha256`` for each evidence file it
   produced. That is already a complete PROV triple (an ``activity``, the
   ``entity`` it produced, and ``wasGeneratedBy`` linking them), so it is always
   emitted.
2. ``lineage.jsonl`` — the run's lineage edges: ``consumed`` is ``used``,
   ``produced_by`` is ``wasGeneratedBy``, and ``replayed_from``, ``derived_from``
   and ``depends_on`` are ``wasDerivedFrom`` with the source derived from the target.

Source 2 alone is not sufficient, and relying on it was a defect. ``lineage.jsonl``
is empty for any run that is not downstream of another run — the single most common
capsule there is — so a first-in-chain capsule exported as a document asserting the
artifact had *no provenance at all*, in the one format an external auditor is most
likely to consume. The capsule knew the answer; the exporter was not reading it.

No external PROV library is required — the JSON is hand-crafted per the spec.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from novafabric._capsule_fs import CapsuleRequiredFileError, read_required_capsule_member
from novafabric._lines import parse_jsonl_text
from novafabric.compliance.export._seal_guard import sealed_export
from novafabric.lineage._types import node_ref_from_edge_dict

# Namespace prefix used for all NovaFabric identifiers
_NF_PREFIX = "nf"
_NF_URI = "https://novafabric.io/terms/"

# W3C PROV namespace
_PROV_PREFIX = "prov"
_PROV_URI = "http://www.w3.org/ns/prov#"

# Edge type → PROV relation mapping
_EDGE_TYPE_TO_PROV: dict[str, str] = {
    "derived": "wasDerivedFrom",
    "used": "used",
    "consumed": "used",
    "generated": "wasGeneratedBy",
    "produced_by": "wasGeneratedBy",
    "influenced": "wasInfluencedBy",
    # Default fallback
    "": "wasDerivedFrom",
}

# The names an edge's two ends go by.
_ENDPOINT_KEYS = ("from_id", "source_id", "source", "from", "to_id", "target_id", "target", "to")

# In these lineage edge types the *source* is the one derived from the target.
_SOURCE_IS_DERIVED = frozenset({"replayed_from", "derived_from", "depends_on"})


class LineageLineRefusedError(CapsuleRequiredFileError):
    """One ``lineage.jsonl`` line holds a value the lineage-edge schema does not allow.

    The message names the line and the field, and no server path.
    """

    def __init__(self, lineno: int, why: str) -> None:
        super().__init__(
            f"lineage.jsonl line {lineno}: {why}; refused",
            rel="lineage.jsonl",
            reason=f"line {lineno}: {why}",
        )


def _require_object_artifact_refs(lineno: int, edge: dict[str, Any]) -> None:
    """Refuse an endpoint whose ``artifact_ref`` is present and not an object."""
    for key in _ENDPOINT_KEYS:
        end = edge.get(key)
        ref = end.get("artifact_ref") if isinstance(end, dict) else None
        if ref is not None and not isinstance(ref, dict):
            raise LineageLineRefusedError(lineno, f"{key!r} artifact_ref is not an object")


def _prov_id(prefix: str, local: str) -> str:
    """Build a prefixed PROV identifier string."""
    return f"{prefix}:{local}"


def _sanitize_id(value: str) -> str:
    """Replace characters illegal in PROV IDs with underscores."""
    import re
    return re.sub(r"[^A-Za-z0-9_\-.]", "_", value)


def _distinct_id(named: dict[str, str], name: str) -> str:
    """The PROV id of *name*; two names in *named* never share one.

    Every id handed out is claimed in *named*, the suffixed ones too: a name can
    be spelled like another's suffixed id.
    """
    safe = candidate = _sanitize_id(name)
    attempt = 1
    while named.setdefault(candidate, name) != name:
        # surrogatepass: a lone surrogate from JSON must not crash the export.
        digest = hashlib.sha256(name.encode("utf-8", "surrogatepass")).hexdigest()
        candidate = f"{safe}_{digest[:12]}" + (f"_{attempt}" if attempt > 1 else "")
        attempt += 1
    return _prov_id(_NF_PREFIX, candidate)


def _node_id(value: object) -> str | None:
    """Normalize a lineage node reference to a stable string id.

    Lineage edges (schema v0.1.0) carry structured ``source``/``target`` nodes —
    e.g. ``{"kind": "run", "run_id": "..."}`` or
    ``{"kind": "asset", "asset_ref": "...@v1"}`` — not bare strings. Older/flat
    schemas used string ids directly. Accept both so PROV-JSON export does not
    crash on real capsules.
    """
    if value is None:
        return None
    if isinstance(value, str):
        return value or None
    if isinstance(value, dict):
        kind = value.get("kind")
        # The whole identity the lineage store uses: an artifact's run and path,
        # an asset's registry. Less than that merged different nodes into one.
        if (kind == "artifact" and value.get("artifact_ref")) or (
            kind == "asset" and value.get("asset_ref")
        ):
            ref = node_ref_from_edge_dict(value)
            return ref if kind == "artifact" else f"asset:{ref}"
        for key in ("run_id", "asset_ref", "id", "ref", "name", "uri"):
            ident = value.get(key)
            if ident:
                return f"{kind}:{ident}" if kind else str(ident)
        return str(kind) if kind else None
    return str(value)


def _seed_from_manifest(
    doc: dict[str, Any],
    capsule_dir: Path,
    runs: dict[str, str],
    entities: dict[str, str],
) -> None:
    """Emit the run's own provenance from ``capsule.yaml``, in place.

    A capsule always knows that run ``R`` produced evidence files ``E1..En``
    between two timestamps. Encoding only ``lineage.jsonl`` discards that, so
    this seeds the activity/entity/wasGeneratedBy core before lineage edges are
    layered on top. A missing or unparseable manifest is not an error — the
    documented skeleton-document behaviour is preserved. A manifest that is
    present but unusable (a link, FIFO, directory) raises
    :class:`~novafabric._capsule_fs.CapsuleRequiredFileError`.
    """
    capsule_text = read_required_capsule_member(
        capsule_dir / "capsule.yaml", operation="compliance export"
    )
    if capsule_text is None:
        return
    try:

        from novafabric import _bounded_yaml  # noqa: PLC0415

        manifest = _bounded_yaml.safe_load(capsule_text) or {}
    except _bounded_yaml.YamlLimitError:
        raise
    except Exception:
        return
    if not isinstance(manifest, dict):
        return

    run_id = manifest.get("run_id")
    if not run_id:
        return
    from novafabric.registry.runs_cache import run_id_of  # noqa: PLC0415

    run_id = run_id_of(manifest, capsule_dir.name)
    aid = _distinct_id(runs, run_id)
    activity: dict[str, Any] = {"prov:type": _prov_id(_NF_PREFIX, "Run")}
    if manifest.get("created_at"):
        activity["prov:startTime"] = str(manifest["created_at"])
    if manifest.get("finished_at"):
        activity["prov:endTime"] = str(manifest["finished_at"])
    command = manifest.get("command")
    if isinstance(command, list):
        activity[_prov_id(_NF_PREFIX, "command")] = " ".join(str(c) for c in command)
    elif command:
        activity[_prov_id(_NF_PREFIX, "command")] = str(command)
    for key in ("status", "exit_code", "capture_mode", "novafabric_version"):
        if manifest.get(key) is not None:
            activity[_prov_id(_NF_PREFIX, key)] = manifest[key]
    doc["activity"].setdefault(aid, activity)

    digests = manifest.get("evidence_digests")
    if not isinstance(digests, dict):
        return

    ordered = sorted(digests.items(), key=lambda kv: str(kv[0]))  # a YAML key may be a number
    for n, (filename, meta) in enumerate(ordered, start=1):
        eid = _distinct_id(entities, f"{run_id}/{filename}")
        entity: dict[str, Any] = {
            "prov:type": _prov_id(_NF_PREFIX, "Evidence"),
            _prov_id(_NF_PREFIX, "filename"): filename,
        }
        if isinstance(meta, dict):
            if meta.get("sha256"):
                entity[_prov_id(_NF_PREFIX, "sha256")] = meta["sha256"]
            if meta.get("size_bytes") is not None:
                entity[_prov_id(_NF_PREFIX, "sizeBytes")] = meta["size_bytes"]
        doc["entity"].setdefault(eid, entity)

        # Distinct relation-id namespace so lineage's own counters cannot collide.
        rid = _prov_id(_NF_PREFIX, f"capsuleGen_{n}")
        doc["wasGeneratedBy"][rid] = {"prov:entity": eid, "prov:activity": aid}


@sealed_export()
def export_prov_json(capsule_dir: Path) -> dict[str, Any]:
    """Generate a W3C PROV-JSON document from ``lineage.jsonl``.

    Args:
        capsule_dir: Path to the capsule directory. Both ``capsule.yaml`` and
            ``lineage.jsonl`` are read from it. If ``lineage.jsonl`` is absent or
            empty the run's own provenance is still emitted from the manifest;
            only a capsule with neither yields the empty skeleton document.

    Returns:
        A ``dict`` conforming to the W3C PROV-JSON schema with keys:
        ``prefix``, ``entity``, ``activity``, ``wasGeneratedBy``,
        ``used``, ``wasDerivedFrom``.

    Raises:
        FileNotFoundError: If ``capsule_dir`` does not exist.
        LineageLineRefusedError: If an edge's ``artifact_ref`` is not an object.
    """
    if not capsule_dir.exists():
        raise FileNotFoundError(f"Capsule directory not found: {capsule_dir}")

    # PROV-JSON skeleton
    doc: dict[str, Any] = {
        "prefix": {
            _PROV_PREFIX: _PROV_URI,
            _NF_PREFIX: _NF_URI,
        },
        "entity": {},
        "activity": {},
        "wasGeneratedBy": {},
        "used": {},
        "wasDerivedFrom": {},
    }

    runs: dict[str, str] = {}  # safe id -> the name that holds it
    entities: dict[str, str] = {}
    _seed_from_manifest(doc, capsule_dir, runs, entities)

    capsule_text = read_required_capsule_member(
        capsule_dir / "lineage.jsonl", operation="compliance export"
    )
    if capsule_text is None:
        return doc

    records = parse_jsonl_text(capsule_text)[0]
    for lineno, record in records:
        _require_object_artifact_refs(lineno, record)
    edges = [edge for _, edge in records]
    if not edges:
        return doc

    relation_counters: dict[str, int] = {}

    def entity_id(node: str) -> str:
        return _distinct_id(entities, node)

    for edge in edges:
        # Extract node IDs from common lineage edge schemas
        from_id: str | None = _node_id(
            edge.get("from_id")
            or edge.get("source_id")
            or edge.get("source")
            or edge.get("from")
        )
        to_id: str | None = _node_id(
            edge.get("to_id")
            or edge.get("target_id")
            or edge.get("target")
            or edge.get("to")
        )
        run_id: str | None = (
            edge.get("run_id")
            or edge.get("capsule_run_id")
            or _node_id(edge.get("source"))
        )
        edge_type = str(edge.get("edge_type") or edge.get("type") or "")
        timestamp: str | None = edge.get("timestamp") or edge.get("created_at")

        # Register activity from run_id
        if run_id:
            aid = _distinct_id(runs, str(run_id))
            if aid not in doc["activity"]:
                activity_entry: dict[str, Any] = {
                    "prov:type": _prov_id(_NF_PREFIX, "Run"),
                }
                if timestamp:
                    activity_entry["prov:startTime"] = timestamp
                doc["activity"][aid] = activity_entry

        # Build relation
        if not from_id or not to_id:
            continue

        prov_relation = _EDGE_TYPE_TO_PROV.get(edge_type, "wasDerivedFrom")
        relation_key = prov_relation

        # Generate a unique relation ID
        relation_counters[relation_key] = relation_counters.get(relation_key, 0) + 1
        rid = _prov_id(_NF_PREFIX, f"{relation_key}_{relation_counters[relation_key]}")

        # A captured edge names its run at one end; that end is an activity.
        source, target = edge.get("source"), edge.get("target")
        run_end = {"consumed": source, "produced_by": target}.get(edge_type)
        if isinstance(run_end, dict) and run_end.get("run_id"):
            aid = _distinct_id(runs, str(run_end["run_id"]))
            doc["activity"].setdefault(aid, {"prov:type": _prov_id(_NF_PREFIX, "Run")})
            eid = entity_id(to_id if edge_type == "consumed" else from_id)
            doc["entity"].setdefault(eid, {"prov:type": _prov_id(_NF_PREFIX, "Capsule")})
            if edge_type == "consumed":
                doc["used"][rid] = {"prov:activity": aid, "prov:entity": eid}
            else:
                doc["wasGeneratedBy"][rid] = {"prov:entity": eid, "prov:activity": aid}
            continue

        from_eid, to_eid = entity_id(from_id), entity_id(to_id)
        for eid in (from_eid, to_eid):
            doc["entity"].setdefault(eid, {"prov:type": _prov_id(_NF_PREFIX, "Capsule")})

        if edge_type in _SOURCE_IS_DERIVED:
            doc["wasDerivedFrom"][rid] = {
                "prov:generatedEntity": from_eid,
                "prov:usedEntity": to_eid,
            }
        elif prov_relation == "wasGeneratedBy":
            # wasGeneratedBy: entity was generated by activity
            doc["wasGeneratedBy"][rid] = {
                "prov:entity": to_eid,
                "prov:activity": from_eid,
            }
        elif prov_relation == "used":
            doc["used"][rid] = {
                "prov:activity": (
                    _distinct_id(runs, str(run_id)) if run_id else from_eid
                ),
                "prov:entity": from_eid,
            }
        else:
            # wasDerivedFrom (default) and wasInfluencedBy
            doc["wasDerivedFrom"][rid] = {
                "prov:generatedEntity": to_eid,
                "prov:usedEntity": from_eid,
            }

    return doc
