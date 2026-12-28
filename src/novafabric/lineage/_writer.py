# src/novafabric/lineage/_writer.py
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from novafabric import _bounded_yaml
from novafabric._capsule_fs import read_required_capsule_member, replace_capsule_file
from novafabric._lines import split_lines
from novafabric.lineage._facets import attach_column_facets, facets_from_tool_calls
from novafabric.lineage._types import (
    LineageEdge,
    consumed_edge_id,
    default_emitter,
    unique_consumed,
)

logger = logging.getLogger(__name__)

#: Optional Artifact fields carried into ``artifact_ref`` (identity stays ``path``).
_ARTIFACT_HINTS = ("name", "content_hash", "media_type")


def _output_artifact_ref(entry: object, run_id: str) -> dict[str, Any] | None:
    """``artifact_ref`` for one manifest ``outputs[]`` entry, or ``None`` to skip it.

    The run-capsule schema makes each entry an Artifact object (``name``, ``path``,
    ``content_hash``, …); older capsules list bare path strings. An inline
    Artifact has no meaningful ``path`` (the schema says it is ignored), so it is
    keyed ``inline:<name>``. Anything else carries no usable path and is skipped
    rather than stringified into a node ref (L14).
    """
    if isinstance(entry, str):
        return {"capsule_run_id": run_id, "path": entry} if entry else None
    if not isinstance(entry, dict):
        return None
    name = entry.get("name")
    path = entry.get("path")
    if entry.get("inline") is True:
        path = f"inline:{name}" if isinstance(name, str) and name else None
    if not isinstance(path, str) or not path:
        return None
    ref: dict[str, Any] = {"capsule_run_id": run_id, "path": path}
    for key in _ARTIFACT_HINTS:
        value = entry.get(key)
        if isinstance(value, str) and value:
            ref[key] = value
    return ref


def _json_object(line: str) -> dict[str, Any] | None:
    """The JSON object on *line*, or ``None`` for anything else.

    A line that is valid JSON but not an object (``null``, a string, a list) is
    skipped like a torn line. It used to raise ``AttributeError`` on ``.get``,
    and capture's best-effort lineage step then wrote no ``lineage.jsonl`` at
    all: every edge of the run, and its run node, were lost for one line.
    """
    try:
        record = json.loads(line)
    except (ValueError, RecursionError):  # torn, or nested past the parser's stack
        return None
    return record if isinstance(record, dict) else None


def _source_records(text: str, name: str, run_id: str) -> list[dict[str, Any]]:
    """The JSON objects of *text*, warning once with the count of lines that are not."""
    records: list[dict[str, Any]] = []
    unusable = 0
    for line in split_lines(text):
        if not line.strip():
            continue
        record = _json_object(line)
        if record is None:
            unusable += 1
        else:
            records.append(record)
    if unusable:
        logger.warning(
            "lineage of run %s: %d line(s) of %s are torn or not JSON objects; "
            "their edges are missing",
            run_id,
            unusable,
            name,
        )
    return records


class LineageWriter:
    """Infer a capsule's lineage edges and write them to ``lineage.jsonl``.

    Args:
        capsule_dir: The capsule to read and write.
        run_id: The run the edges belong to.
        version: The ``emitter.version`` of each edge; defaults to the installed
            ``novafabric`` version.
    """

    def __init__(self, capsule_dir: Path, run_id: str, version: str | None = None) -> None:
        self._capsule_dir = capsule_dir
        self._run_id = run_id
        self._version = version if version is not None else default_emitter()["version"]

    def infer(self) -> list[LineageEdge]:
        """Edges from the capsule: consumed inputs, ``produced_by`` outputs, ``replayed_from``."""
        edges: list[LineageEdge] = []
        edges.extend(self._consumed_edges())
        edges.extend(self._produced_by_edges())
        replay_edge = self._replayed_from_edge()
        if replay_edge is not None:
            edges.append(replay_edge)
        # ADR-0090 Half 1 — column facets from captured SQL (fail-open).
        attach_column_facets(edges, facets_from_tool_calls(self._capsule_dir))
        return edges

    def write(self, edges: list[LineageEdge]) -> Path:
        """Atomically replace the capsule's ``lineage.jsonl`` with *edges*; return its path."""
        from novafabric.capsule._manifest_write import refuse_covered_write  # noqa: PLC0415

        path = self._capsule_dir / "lineage.jsonl"
        refuse_covered_write(path)
        from novafabric.capsule._manifest_write import say_uncovered  # noqa: PLC0415

        say_uncovered(path)
        lines = [json.dumps(e.as_dict(), ensure_ascii=False) for e in edges]
        # An atomic rename: never written through a link planted at the name.
        from novafabric.capsule._relist import relisted  # noqa: PLC0415

        with relisted(path):
            replace_capsule_file(
                self._capsule_dir,
                "lineage.jsonl",
                ("\n".join(lines) + ("\n" if lines else "")).encode("utf-8"),
                operation="lineage write",
            )
        return path

    def _consumed_edges(self) -> list[LineageEdge]:
        # Absent: no edges. Present but unusable (a link, FIFO, directory):
        # CapsuleRequiredFileError -- lineage is never written from a stand-in.
        capsule_text = read_required_capsule_member(
            self._capsule_dir / "assets.jsonl", operation="lineage"
        )
        if capsule_text is None:
            return []
        edges: list[LineageEdge] = []
        for record in _source_records(capsule_text, "assets.jsonl", self._run_id):
            asset_ref = record.get("asset_ref", "")
            registry = record.get("registry", "local")
            # A non-string ref or registry would be stringified into the node
            # ref (L14). Not defaulted to "local": that would merge the record
            # into a real local asset's node.
            if not isinstance(asset_ref, str) or not asset_ref:
                continue
            if not isinstance(registry, str) or not registry:
                continue
            # C-1.1 — propagate status_at_consumption into edge facets when
            # the consumption record was written with that field present.
            status_at_consumption = record.get("status_at_consumption")
            facets: dict[str, Any] | None = None
            if status_at_consumption is not None:
                facets = {"status_at_consumption": status_at_consumption}
            source = {"kind": "run", "run_id": self._run_id}
            target = {"kind": "asset", "asset_ref": asset_ref, "registry": registry}
            edges.append(
                LineageEdge(
                    edge_id=consumed_edge_id(self._run_id, source, target, facets),
                    edge_type="consumed",
                    source=source,
                    target=target,
                    confidence="observed",
                    capsule_run_id=self._run_id,
                    emitter={"name": "novafabric", "version": self._version},
                    evidence_refs=["assets.jsonl"],
                    facets=facets,
                )
            )
        return unique_consumed(edges)

    def _produced_by_edges(self) -> list[LineageEdge]:
        edges: list[LineageEdge] = []
        edges.extend(self._produced_by_edges_from_manifest())
        edges.extend(self._produced_by_edges_from_file())
        return edges

    def _produced_by_edges_from_manifest(self) -> list[LineageEdge]:
        capsule_text = read_required_capsule_member(
            self._capsule_dir / "capsule.yaml", operation="lineage"
        )
        if capsule_text is None:
            return []
        try:
            manifest: Any = _bounded_yaml.safe_load(capsule_text) or {}
        except _bounded_yaml.YamlLimitError:
            raise
        except Exception:
            return []
        outputs = manifest.get("outputs") if isinstance(manifest, dict) else None
        if not isinstance(outputs, list):
            return []
        edges: list[LineageEdge] = []
        for entry in outputs:
            artifact_ref = _output_artifact_ref(entry, self._run_id)
            if artifact_ref is None:
                continue
            edges.append(
                LineageEdge(
                    edge_type="produced_by",
                    source={"kind": "artifact", "artifact_ref": artifact_ref},
                    target={"kind": "run", "run_id": self._run_id},
                    confidence="inferred",
                    capsule_run_id=self._run_id,
                    emitter={"name": "novafabric", "version": self._version},
                    evidence_refs=["capsule.yaml"],
                )
            )
        return edges

    def _produced_by_edges_from_file(self) -> list[LineageEdge]:
        """Read produced.jsonl written by record_produced() and emit produced_by edges."""
        capsule_text = read_required_capsule_member(
            self._capsule_dir / "produced.jsonl", operation="lineage"
        )
        if capsule_text is None:
            return []
        edges: list[LineageEdge] = []
        for record in _source_records(capsule_text, "produced.jsonl", self._run_id):
            path = record.get("path", "")
            if not isinstance(path, str) or not path:
                continue
            edges.append(
                LineageEdge(
                    edge_type="produced_by",
                    source={"kind": "artifact",
                            "artifact_ref": {
                                "capsule_run_id": self._run_id,
                                "path": path,
                            }},
                    target={"kind": "run", "run_id": self._run_id},
                    confidence="declared",
                    capsule_run_id=self._run_id,
                    emitter={"name": "novafabric", "version": self._version},
                    evidence_refs=["produced.jsonl"],
                )
            )
        return edges

    def _replayed_from_edge(self) -> LineageEdge | None:
        capsule_text = read_required_capsule_member(
            self._capsule_dir / "capsule.yaml", operation="lineage"
        )
        if capsule_text is None:
            return None
        try:
            manifest: Any = _bounded_yaml.safe_load(capsule_text) or {}
        except _bounded_yaml.YamlLimitError:
            raise
        except Exception:
            return None
        if not isinstance(manifest, dict):
            return None
        original_run_id = manifest.get("replay_of_run_id", "") or ""
        if not isinstance(original_run_id, str) or not original_run_id:
            return None
        return LineageEdge(
            edge_type="replayed_from",
            source={"kind": "run", "run_id": self._run_id},
            target={"kind": "run", "run_id": original_run_id},
            confidence="declared",
            capsule_run_id=self._run_id,
            emitter={"name": "novafabric", "version": self._version},
            evidence_refs=["capsule.yaml"],
        )
