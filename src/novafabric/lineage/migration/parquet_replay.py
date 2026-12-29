"""E-1: Read lineage edges from JSONL and convert to Parquet via PyArrow."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

from novafabric.lineage._types import DEFAULT_CONFIDENCE, EDGE_RECORD_KEYS, endpoint_column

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
        # The rest of the record; the last three as JSON, null when the line has none.
        pa.field("direction", pa.string()),
        pa.field("emitter", pa.string()),
        pa.field("facets", pa.string()),
        pa.field("evidence_refs", pa.string()),
        # JSON list of the keys of the line that no column holds.
        pa.field("uncarried", pa.string()),
    ]
)

#: Columns added after the first format, with the JSON type of each value.
JSON_COLUMNS: dict[str, type] = {"emitter": dict, "facets": dict, "evidence_refs": list}

#: Keys of a record whose value is text.
TEXT_KEYS: tuple[str, ...] = (
    "capsule_run_id",
    "confidence",
    "created_at",
    "direction",
    "edge_id",
    "edge_type",
    "schema_version",
)

#: Keys named per record; a line can hold any number of them.
_MAX_UNCARRIED = 20


def uncarried_keys(record: dict[str, Any]) -> list[str]:
    """The keys of *record* whose value a lineage edge cannot hold.

    A key an edge has no place for, a ``facets``, ``evidence_refs`` or ``emitter``
    of the wrong type, or a text field that holds something else, ``null`` included:
    the edge is kept without it.
    """
    wrong = [
        key for key, kind in JSON_COLUMNS.items()
        if record.get(key) is not None and not isinstance(record[key], kind)
    ]
    wrong += [key for key in TEXT_KEYS if key in record and not isinstance(record[key], str)]
    unknown = sorted(
        str(key)[:64] for key, value in record.items()
        if key not in EDGE_RECORD_KEYS and value is not None
    )
    return wrong + unknown[:_MAX_UNCARRIED]


def text_field(record: dict[str, Any], key: str, default: str = "") -> str:
    """The text at *key*; *default* when the record holds no text there.

    Never ``str()`` of another value: a ``null`` was stored as the word ``None``.
    """
    value = record.get(key)
    return value if isinstance(value, str) else default


def _json_or_null(record: dict[str, Any], key: str) -> str | None:
    value = record.get(key)
    return json.dumps(value) if isinstance(value, JSON_COLUMNS[key]) else None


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
                details = {key: _json_or_null(obj, key) for key in JSON_COLUMNS}
                extra = uncarried_keys(obj)
            except (ValueError, RecursionError):
                log.warning("lineage JSONL: line %d is not an edge record; left out", lineno)
                if bad_lines is not None:
                    bad_lines.append(lineno)
                continue
            rows["edge_id"].append(text_field(obj, "edge_id"))
            rows["edge_type"].append(text_field(obj, "edge_type"))
            rows["source_run_id"].append(endpoint_column(source))
            rows["target_run_id"].append(endpoint_column(target))
            rows["confidence"].append(text_field(obj, "confidence", DEFAULT_CONFIDENCE))
            rows["capsule_run_id"].append(text_field(obj, "capsule_run_id"))
            rows["schema_version"].append(text_field(obj, "schema_version", "0.1.0"))
            rows["created_at"].append(text_field(obj, "created_at"))
            rows["source_node"].append(source_node)
            rows["target_node"].append(target_node)
            rows["direction"].append(text_field(obj, "direction", "source_to_target"))
            for key, encoded in details.items():
                rows[key].append(encoded)
            rows["uncarried"].append(json.dumps(extra) if extra else None)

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
