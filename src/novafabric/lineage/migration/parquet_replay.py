"""E-1: Read lineage edges from JSONL and convert to Parquet via PyArrow."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

log = logging.getLogger(__name__)

# Canonical schema for the lineage edge Parquet table.
_EDGE_SCHEMA = pa.schema(
    [
        pa.field("edge_id", pa.string()),
        pa.field("edge_type", pa.string()),
        pa.field("source_run_id", pa.string()),
        pa.field("target_run_id", pa.string()),
        pa.field("confidence", pa.string()),
        pa.field("capsule_run_id", pa.string()),
        pa.field("schema_version", pa.string()),
        pa.field("created_at", pa.string()),
        # The whole endpoint as JSON. The *_run_id columns cannot say what kind of
        # node an endpoint is, so without these every node reads back as a run.
        pa.field("source_node", pa.string()),
        pa.field("target_node", pa.string()),
    ]
)


def _extract_run_id(node: dict[str, Any]) -> str:
    """Extract the run-id string from a source/target node dict."""
    kind = node.get("kind", "")
    if kind == "run":
        return str(node.get("run_id", ""))
    return str(node.get("ref", str(node)))


def edges_from_jsonl(path: Path, *, bad_lines: list[int] | None = None) -> pa.Table:
    """Read LineageEdge records from a .jsonl file, return as PyArrow table.

    A line that holds no edge record (a torn write, disk damage, a hand edit) is
    left out and logged, never raised. Its line number is added to *bad_lines*; a
    caller that treats the table as the complete lineage must pass it and say so.
    """
    rows: dict[str, list[Any]] = {field.name: [] for field in _EDGE_SCHEMA}

    with path.open("rb") as fh:
        for lineno, raw in enumerate(fh, start=1):
            line = raw.strip()
            if not line:
                continue
            try:
                obj = json.loads(line.decode("utf-8"))
                if not isinstance(obj, dict):
                    raise ValueError("not an object")
                source, target = obj.get("source", {}), obj.get("target", {})
                if not isinstance(source, dict) or not isinstance(target, dict):
                    raise ValueError("source or target is not an object")
                source_node, target_node = json.dumps(source), json.dumps(target)
            except (ValueError, RecursionError):
                log.warning("lineage JSONL: line %d is not an edge record; left out", lineno)
                if bad_lines is not None:
                    bad_lines.append(lineno)
                continue
            rows["edge_id"].append(str(obj.get("edge_id", "")))
            rows["edge_type"].append(str(obj.get("edge_type", "")))
            rows["source_run_id"].append(_extract_run_id(source))
            rows["target_run_id"].append(_extract_run_id(target))
            rows["confidence"].append(str(obj.get("confidence", "")))
            rows["capsule_run_id"].append(str(obj.get("capsule_run_id", "")))
            rows["schema_version"].append(str(obj.get("schema_version", "0.1.0")))
            rows["created_at"].append(str(obj.get("created_at", "")))
            rows["source_node"].append(source_node)
            rows["target_node"].append(target_node)

    arrays = [pa.array(rows[field.name], type=field.type) for field in _EDGE_SCHEMA]
    return pa.table(arrays, schema=_EDGE_SCHEMA)


def edges_to_parquet(table: pa.Table, output_path: Path) -> Path:
    """Write a PyArrow edges table to a Parquet file. Returns output_path."""
    pq.write_table(table, str(output_path))
    return output_path


def jsonl_to_parquet(
    jsonl_path: Path, output_path: Path, *, bad_lines: list[int] | None = None
) -> Path:
    """Convert a lineage JSONL file to Parquet. Returns output_path."""
    table = edges_from_jsonl(jsonl_path, bad_lines=bad_lines)
    return edges_to_parquet(table, output_path)
