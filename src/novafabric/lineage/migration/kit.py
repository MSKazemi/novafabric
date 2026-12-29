"""E-3: Migration engine — reads Parquet or ObjectCapsuleStore, writes to target store.

Two migration sources are supported:

  1. ``migrate()`` — reads from a Parquet file (deprecated; kept for backward
     compat with existing tooling).  Emits ``DeprecationWarning`` on call.
  2. ``migrate_from_ocs()`` — reads lineage edges from every capsule archived in
     an ``ObjectCapsuleStore`` by unpacking the ``lineage.jsonl`` file inside
     each capsule ZIP archive.  This is the ADR-0022-compliant path: lineage
     data is derived from the ObjectCapsuleStore manifest chain, not from an
     external Parquet dump.

Both functions share the same divergence check and ``--commit`` / dry-run
semantics, and both name in ``not_carried`` the edge fields that did not reach, or
cannot be confirmed in, the target.
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import warnings
import zipfile
from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pyarrow.parquet as pq

from novafabric.diff._shape import (
    TooDeepError,
    TooManyValuesError,
    UnbalancedError,
    scan_json_line,
)
from novafabric.evidence.bundle_verify import open_member
from novafabric.lineage._types import (
    DEFAULT_CONFIDENCE,
    EDGE_RECORD_KEYS,
    EmptyLineageIdentityError,
    LineageEdge,
    endpoint_column,
    require_node_identity,
    unique_consumed,
    unknown_emitter,
    with_artifact_run,
)
from novafabric.lineage.migration.parquet_replay import (
    JSON_COLUMNS,
    text_field,
    uncarried_keys,
)
from novafabric.lineage.migration.validate import (
    MAX_LISTED,
    against_target,
    artifact_run,
    differing_edge_records,
    first_per_edge_id,
    unattributed_artifacts,
    validate_stores,
)
from novafabric.lineage.store import AbstractLineageStore

if TYPE_CHECKING:
    from novafabric.object_capsule_store.client import ObjectCapsuleStore

log = logging.getLogger(__name__)

#: Bounds on one capsule's ``lineage.jsonl``, which a small archive can inflate without
#: limit. A typical edge is 300 to 500 bytes and 27 to 36 values, so
#: :data:`MAX_LINEAGE_VALUES` is reached first, at some 110,000 to 150,000 edges.
MAX_LINEAGE_BYTES = 64 * 1024 * 1024
MAX_LINEAGE_EDGES = 250_000
MAX_LINEAGE_LINE_VALUES = 100_000
MAX_LINEAGE_LINE_DEPTH = 200
#: What one file's lines may hold together, counted as :func:`scan_json_line` does.
MAX_LINEAGE_VALUES = 4_000_000
#: What one committing :func:`migrate_from_ocs` call keeps in memory over all capsules.
MAX_MIGRATION_EDGES = 500_000
MAX_MIGRATION_BYTES = 256 * 1024 * 1024
MAX_MIGRATION_VALUES = 8_000_000
#: Names ``not_carried`` collects from the data; the edge's own fields are always named.
MAX_NOT_CARRIED = 50
_MORE_KEYS = "further keys (not named)"
#: Fields where empty text is no value. Releases up to 0.127.0 stored it as it is, so it
#: is named, not rewritten.
_NEVER_EMPTY = {
    "confidence": "confidence", "direction": "direction", "schema_version": "version",
}


class MigrationDivergenceError(Exception):
    """Raised when validate=True and divergence is detected after loading."""


class MigrationTooLargeError(Exception):
    """One committing call would hold more lineage than the limit."""


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


#: A row without one of these names no edge, or no endpoint.
_REQUIRED_PARQUET_COLUMNS = ("edge_id", "edge_type", "source_run_id", "target_run_id")

#: Record key -> the Parquet column that holds it, for the columns a file may lack.
_OPTIONAL_PARQUET_COLUMNS = {
    "source": "source_node",
    "target": "target_node",
    "direction": "direction",
    "emitter": "emitter",
    "facets": "facets",
    "evidence_refs": "evidence_refs",
}

#: What a target that cannot give records back is not known to hold.
_BEYOND_THE_GRAPH = EDGE_RECORD_KEYS - {"edge_id", "edge_type", "source", "target"}


def _note_uncarried(not_carried: set[str], names: Iterable[str]) -> None:
    """Add *names*; every line can bring new keys, so only so many are listed."""
    for name in names:
        if name in EDGE_RECORD_KEYS or len(not_carried) < MAX_NOT_CARRIED:
            not_carried.add(name[:64])
        elif name not in not_carried:
            not_carried.add(_MORE_KEYS)


def _note_empty(not_carried: set[str], edge: LineageEdge) -> None:
    """Name each field of *edge* that holds empty text where a value is expected."""
    for name, what in _NEVER_EMPTY.items():
        if not getattr(edge, name):
            not_carried.add(f"{name} (empty: not a {what}, kept as it is)")


def _write_new(
    edges: list[LineageEdge], target: AbstractLineageStore, held: set[str]
) -> None:
    """Insert the first edge of each ``edge_id`` that *target* does not hold."""
    written = set(held)
    for edge in edges:
        if edge.edge_id not in written:
            written.add(edge.edge_id)
            target.insert(edge)


def _keeps_records(target: AbstractLineageStore) -> bool:
    return target.edge_records([]) is not None


def _parquet_endpoint(row: dict[str, Any], side: str) -> dict[str, Any]:
    """The ``source`` or ``target`` node of a Parquet row.

    Files written before the ``*_node`` columns existed hold only a run id, so
    every endpoint of those reads as a run.

    Raises:
        ValueError: the node column holds something other than a JSON object.
    """
    raw = row.get(f"{side}_node")
    if not raw:
        return {"kind": "run", "run_id": str(row.get(f"{side}_run_id", ""))}
    try:
        node = json.loads(str(raw))
    except (ValueError, RecursionError):
        node = None
    if not isinstance(node, dict):
        raise ValueError(f"{side}_node is not a JSON object (nothing was written)")
    return node


def _parquet_json(row: dict[str, Any], column: str) -> Any:
    """The decoded value of a JSON column; None when the file or the row has none.

    Raises:
        ValueError: the column holds something other than its JSON type.
    """
    raw = row.get(column)
    if not raw:
        return None
    try:
        value = json.loads(str(raw))
    except (ValueError, RecursionError):
        value = None
    if not isinstance(value, JSON_COLUMNS[column]):
        kind = JSON_COLUMNS[column].__name__
        raise ValueError(f"{column} is not a JSON {kind} (nothing was written)")
    return value


def _parquet_uncarried(row: dict[str, Any]) -> list[str]:
    """The record keys the writer of this row could not put in the file."""
    raw = row.get("uncarried")
    if not raw:
        return []
    try:
        names = json.loads(str(raw))
    except (ValueError, RecursionError):
        names = None
    if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
        raise ValueError("uncarried is not a JSON list of names (nothing was written)")
    return names


def _parquet_text(row: dict[str, Any], column: str, default: str) -> str:
    """The text of *column*, empty text included; *default* when the row has none."""
    value = row.get(column)
    return default if value is None else str(value)


def _parquet_row_to_edge(row: dict[str, Any]) -> LineageEdge:
    """Reconstruct a LineageEdge from a Parquet row dict."""
    capsule_run_id = str(row.get("capsule_run_id") or "")
    emitter = _parquet_json(row, "emitter")
    return LineageEdge(
        edge_id=str(row.get("edge_id", "")),
        edge_type=str(row.get("edge_type", "")),
        source=with_artifact_run(_parquet_endpoint(row, "source"), capsule_run_id),
        target=with_artifact_run(_parquet_endpoint(row, "target"), capsule_run_id),
        confidence=_parquet_text(row, "confidence", DEFAULT_CONFIDENCE),
        capsule_run_id=capsule_run_id,
        schema_version=_parquet_text(row, "schema_version", "0.1.0"),
        created_at=str(row.get("created_at") or ""),
        direction=_parquet_text(row, "direction", "source_to_target"),
        emitter=unknown_emitter() if emitter is None else emitter,
        facets=_parquet_json(row, "facets"),
        evidence_refs=_parquet_json(row, "evidence_refs"),
    )


def _edges_from_lineage_jsonl(data: str | bytes, capsule_run_id: str) -> list[LineageEdge]:
    """Parse lineage.jsonl content and return a list of ``LineageEdge`` objects.

    Each non-empty line is expected to be a JSON object conforming to the
    lineage-edge schema.  Malformed lines are skipped with a warning.

    Args:
        data:           Raw text (str) or UTF-8 bytes of a ``lineage.jsonl`` file.
        capsule_run_id: The run_id of the capsule that owns this lineage file.
                        Used as a fallback when the edge record does not carry
                        its own ``capsule_run_id``.

    Returns:
        List of ``LineageEdge`` objects (may be empty).
    """
    return _parse_lineage_jsonl(data, capsule_run_id)[0]


def _parse_lineage_jsonl(
    data: str | bytes,
    capsule_run_id: str,
    usage: dict[str, int] | None = None,
    not_carried: set[str] | None = None,
    stated: dict[str, set[str]] | None = None,
) -> tuple[list[LineageEdge], int]:
    """``(edges, skipped)`` for one ``lineage.jsonl``; *skipped* counts unusable lines.

    A line that is valid JSON but not an object, or whose ``source``/``target`` is
    not an object, is skipped like a line that is not JSON. It used to raise
    ``AttributeError`` out of the loop and lose the capsule's other edges too.

    *usage*, when given, receives the ``values`` scanned and the lines ``skipped``,
    also when the file is refused: the work was done either way. *not_carried*
    receives the name of each field of a kept line that its edge does not hold or
    holds with no valid value, and *stated* the ``edge_id`` of each kept line under
    ``capsule_run_id``, ``source`` or ``target`` when the line names that capsule
    itself (:func:`~novafabric.lineage.migration.validate.against_target`).

    Raises:
        ValueError: the lines together hold more than :data:`MAX_LINEAGE_VALUES`.
    """
    if isinstance(data, str):
        data = data.encode("utf-8", errors="replace")
    edges: list[LineageEdge] = []
    skipped = 0
    values = 0
    # One line at a time: a list of every line costs more than the file.
    try:
        for lineno, raw_line in enumerate(io.BytesIO(data), start=1):
            line = raw_line.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            if values > MAX_LINEAGE_VALUES:
                break
            try:
                try:
                    values += scan_json_line(
                        line.encode("utf-8"),
                        MAX_LINEAGE_LINE_VALUES,
                        MAX_LINEAGE_LINE_DEPTH,
                        refuse_unbalanced=True,
                    )
                except (TooManyValuesError, TooDeepError, UnbalancedError):
                    values += MAX_LINEAGE_LINE_VALUES  # a refused line was still scanned
                    raise
                record = json.loads(line)
                if not isinstance(record, dict):
                    raise TypeError(f"a JSON {type(record).__name__}, not an object")
                for side in ("source", "target"):
                    if not isinstance(record.get(side, {}), dict):
                        raise TypeError(f"{side} is not an object")
                facets = record.get("facets")
                emitter = record.get("emitter")
                evidence_refs = record.get("evidence_refs")
                stated_run_id = text_field(record, "capsule_run_id")
                edge_run_id = stated_run_id or capsule_run_id
                edge = LineageEdge(
                    # Every backend deduplicates on edge_id: a line without one
                    # gets its own, or all but the first of them would be lost.
                    edge_id=text_field(record, "edge_id")
                    or hashlib.sha256(raw_line.strip()).hexdigest()[:26],
                    edge_type=text_field(record, "edge_type"),
                    source=with_artifact_run(record.get("source", {}), edge_run_id),
                    target=with_artifact_run(record.get("target", {}), edge_run_id),
                    confidence=text_field(record, "confidence", DEFAULT_CONFIDENCE),
                    capsule_run_id=edge_run_id,
                    schema_version=text_field(record, "schema_version", "0.1.0"),
                    created_at=text_field(record, "created_at"),
                    direction=text_field(record, "direction", "source_to_target"),
                    # status_at_consumption is part of what makes a consumption one fact.
                    facets=facets if isinstance(facets, dict) else None,
                    evidence_refs=evidence_refs if isinstance(evidence_refs, list) else None,
                    emitter=emitter if isinstance(emitter, dict) else unknown_emitter(),
                )
                # Refused here, or the store refuses it with other edges already written.
                require_node_identity(edge.source)
                require_node_identity(edge.target)
                # A consumed edge's endpoints are resolved again below, outside this
                # handler: one that cannot be resolved costs this line only.
                unique_consumed([edge])
                edges.append(edge)
                if not_carried is not None:
                    _note_uncarried(not_carried, uncarried_keys(record))
                    _note_empty(not_carried, edge)
                if stated is not None:
                    keys = [
                        side for side in ("source", "target")
                        if artifact_run(record.get(side, {}))
                    ]
                    if stated_run_id:
                        keys.append("capsule_run_id")
                    for key in keys:
                        stated.setdefault(key, set()).add(edge.edge_id)
            except (
                AttributeError, ValueError, KeyError, TypeError, RecursionError,
                TooManyValuesError, TooDeepError, UnbalancedError,
            ) as exc:
                skipped += 1
                log.warning(
                    "lineage.jsonl line %d in capsule %r skipped: %s",
                    lineno, capsule_run_id, exc,
                )
    finally:
        if usage is not None:
            usage.update(values=values, skipped=skipped)
    if values > MAX_LINEAGE_VALUES:
        raise ValueError(f"lineage.jsonl holds more than {MAX_LINEAGE_VALUES} JSON values")

    def carry_stated(kept: LineageEdge, dropped: LineageEdge) -> None:
        # What a dropped repeat states holds for the line that stands for it.
        for ids in (stated or {}).values():
            if dropped.edge_id in ids:
                ids.add(kept.edge_id)

    return unique_consumed(edges, carry_stated), skipped


def _edges_from_capsule_bytes(capsule_bytes: bytes, capsule_run_id: str) -> list[LineageEdge]:
    """Extract lineage edges from a capsule ZIP archive.

    Capsule archives store lineage as a ``lineage.jsonl`` member file inside
    the ZIP.  If no such file exists, an empty list is returned (capsules may
    legitimately have no lineage edges).

    Args:
        capsule_bytes:  Raw bytes of the capsule ZIP archive.
        capsule_run_id: The run_id associated with this capsule.

    Returns:
        List of ``LineageEdge`` objects extracted from ``lineage.jsonl``.
    """
    edges, _skipped, _readable = _read_capsule_lineage(capsule_bytes, capsule_run_id)
    return edges


def _read_capsule_lineage(
    capsule_bytes: bytes,
    capsule_run_id: str,
    usage: dict[str, int] | None = None,
    not_carried: set[str] | None = None,
    stated: dict[str, set[str]] | None = None,
) -> tuple[list[LineageEdge], int, bool]:
    """``(edges, skipped_lines, readable)`` for one capsule archive.

    ``readable`` is False when the archive or its ``lineage.jsonl`` could not be
    read — not the same as a capsule that has no lineage, which is readable with
    no edges. *usage*, when given, receives the ``bytes`` read, the ``values``
    scanned and the lines ``skipped``, also for a capsule that is then refused.
    *not_carried* and *stated* are filled as in :func:`_parse_lineage_jsonl`.
    """
    try:
        with zipfile.ZipFile(io.BytesIO(capsule_bytes)) as zf:
            names = zf.namelist()
            # Accept both bare "lineage.jsonl" and prefixed "<run_id>/lineage.jsonl"
            matches = [n for n in names if n == "lineage.jsonl" or n.endswith("/lineage.jsonl")]
            if not matches:
                return [], 0, True
            # Use the first match (there should only be one)
            # A sized read of a stored or deflated member stops there.
            with open_member(zf, matches[0]) as member:
                raw = member.read(MAX_LINEAGE_BYTES + 1)
        if usage is not None:
            usage["bytes"] = len(raw)
        if len(raw) > MAX_LINEAGE_BYTES:
            raise ValueError(f"lineage.jsonl is larger than {MAX_LINEAGE_BYTES} bytes")
        if raw.count(b"\n") > MAX_LINEAGE_EDGES:
            raise ValueError(f"lineage.jsonl holds more than {MAX_LINEAGE_EDGES} lines")
        edges, skipped = _parse_lineage_jsonl(raw, capsule_run_id, usage, not_carried, stated)
    except zipfile.BadZipFile:
        log.warning(
            "Capsule %r is not a valid ZIP archive — skipping lineage extraction",
            capsule_run_id,
        )
        return [], 0, False
    except Exception as exc:
        log.warning(
            "Failed to extract lineage from capsule %r: %s — skipping",
            capsule_run_id, exc,
        )
        return [], 0, False
    return edges, skipped, True


def _run_divergence_check(
    edges: list[LineageEdge],
    target: AbstractLineageStore,
    run_ids_sample: list[str] | None,
    run_id_set: set[str],
    skip: set[str] | None = None,
) -> int:
    """Run the divergence check.

    Builds a temporary SQLite store from *edges* and compares provenance /
    blast_radius / replay_chain query results against *target*, then each edge
    record against the one *target* holds, leaving out the keys in *skip*.

    Returns the number of differences.  Raises
    ``MigrationDivergenceError`` if there is one.
    """
    import tempfile

    from novafabric.lineage.backends.sqlite import SqliteLineageStore

    sample = run_ids_sample if run_ids_sample is not None else list(run_id_set)
    tmp_db = Path(tempfile.mkdtemp()) / "migration_src.db"
    source_store = SqliteLineageStore(db_path=tmp_db)
    for edge in edges:
        source_store.insert(edge)

    reports = validate_stores(source_store, target, sample, max_depth=5)
    records = differing_edge_records(
        first_per_edge_id(edges, skip or ())[0], target, skip or ()
    )
    diverged = len(reports) + len(records)
    if diverged > 0:
        raise MigrationDivergenceError(
            f"Migration divergence detected: {len(reports)} query result(s) and "
            f"{len(records)} edge record(s) differ between source and target. "
            f"Edge records: {records[:MAX_LISTED]}. Reports: {reports}"
        )
    return diverged


# ---------------------------------------------------------------------------
# Primary migration path: ObjectCapsuleStore (ADR-0022)
# ---------------------------------------------------------------------------


def migrate_from_ocs(
    ocs: "ObjectCapsuleStore",
    tenant: str,
    dest_store: AbstractLineageStore,
    *,
    run_ids: list[str] | None = None,
    validate: bool = True,
    commit: bool = False,
    run_ids_sample: list[str] | None = None,
) -> dict[str, Any]:
    """Migrate lineage edges from an ObjectCapsuleStore to a target lineage store.

    Derives lineage data from the OCS manifest chain per ADR-0022: for each
    capsule committed in the store, unpacks the capsule ZIP archive and reads
    the ``lineage.jsonl`` member file.  This is the canonical, recommended
    migration path.

    Algorithm:
      1. Call ``ocs.list_capsules(tenant, run_id)`` for each run in *run_ids*
         (or enumerate all run_ids visible in the OCS when *run_ids* is None).
      2. For each capsule URI, call ``ocs.get_capsule(tenant, run_id, uri)`` to
         fetch the capsule bytes.
      3. Unpack the ZIP archive and parse ``lineage.jsonl``.
      4. Accumulate all ``LineageEdge`` objects.
      5. Optionally commit them to *dest_store* and run a divergence check.

    Args:
        ocs:            ``ObjectCapsuleStore`` instance to read from.
        tenant:         Tenant identifier used for all OCS look-ups.
        dest_store:     Target ``AbstractLineageStore`` to write edges into.
        run_ids:        Explicit list of run_ids to migrate.  When ``None``,
                        the caller must provide them; there is no global
                        enumeration API on OCS (by design — FR-05).
        validate:       When ``True`` (default), run the divergence check after
                        writing.  Raises ``MigrationDivergenceError`` on
                        divergence.
        commit:         When ``False`` (default), perform a dry run: count edges
                        but do not write to *dest_store*.
        run_ids_sample: Optional subset of run_ids to use for the divergence
                        check.  Defaults to all run_ids encountered.

    Returns:
        ``{"loaded": int, "diverged": int, "committed": bool, "capsules_scanned": int,
        "skipped_lines": int, "capsules_unreadable": list[str], "not_carried":
        list[str]}``. ``not_carried`` names the edge fields that did not reach
        *dest_store* or cannot be read back from it, and, on a committing call,
        each ``edge_id`` repeated with a different record (the store keeps the
        first). The migration is complete only when it is empty. ``skipped_lines``
        counts ``lineage.jsonl`` lines that held no usable edge, and
        ``capsules_unreadable`` names (``run_id:uri``) each capsule whose archive or
        ``lineage.jsonl`` could not be read, so its edges are missing from
        ``loaded``. The divergence check compares the target against these same
        parsed edges, so it cannot see what was skipped: read these two keys
        before trusting a migration as complete.

    Raises:
        MigrationDivergenceError: if *validate* is ``True`` and divergence is
                                  detected between the reconstructed source and
                                  *dest_store*.
        MigrationTooLargeError:   if *commit* is ``True`` and the runs hold more than
                                  :data:`MAX_MIGRATION_EDGES` edges,
                                  :data:`MAX_MIGRATION_VALUES` values or
                                  :data:`MAX_MIGRATION_BYTES` bytes of lineage.
                                  The values and bytes of a refused capsule count too.
    """
    if run_ids is None:
        run_ids = []
    if not run_ids:
        log.warning(
            "migrate_from_ocs: run_ids is empty — no capsules will be scanned. "
            "Pass an explicit list of run_ids to migrate."
        )
        return {
            "loaded": 0,
            "diverged": 0,
            "committed": False,
            "capsules_scanned": 0,
            "skipped_lines": 0,
            "capsules_unreadable": [],
            "not_carried": [],
        }

    all_edges: list[LineageEdge] = []
    run_id_set: set[str] = set()
    capsules_scanned = 0
    skipped_lines = 0
    capsules_unreadable: list[str] = []
    not_carried: set[str] = set()
    stated: dict[str, set[str]] = {}
    keeps_records = _keeps_records(dest_store)
    loaded = kept_bytes = kept_values = 0

    for run_id in run_ids:
        uris = ocs.list_capsules(tenant=tenant, run_id=run_id)
        for uri in uris:
            capsules_scanned += 1
            capsule_bytes = ocs.get_capsule(tenant=tenant, run_id=run_id, capsule_uri=uri)
            usage: dict[str, int] = {}
            edges, skipped, readable = _read_capsule_lineage(
                capsule_bytes,
                capsule_run_id=run_id,
                usage=usage,
                not_carried=not_carried,
                # Only a commit compares; a dry run has no limit on what it reads.
                stated=stated if commit else None,
            )
            # A refused capsule returns no count; its usage still holds one.
            skipped_lines += usage.get("skipped", skipped)
            if not readable:
                capsules_unreadable.append(f"{run_id}:{uri}")
            loaded += len(edges)
            if not commit:
                continue  # a dry run only counts
            kept_bytes += usage.get("bytes", 0)
            kept_values += usage.get("values", 0)
            if (
                loaded > MAX_MIGRATION_EDGES
                or kept_bytes > MAX_MIGRATION_BYTES
                or kept_values > MAX_MIGRATION_VALUES
            ):
                raise MigrationTooLargeError(
                    "the lineage of these runs is too large for one call: "
                    "pass fewer run_ids at a time (nothing was written)"
                )
            for edge in edges:
                all_edges.append(edge)
                run_id_set.update(
                    endpoint_column(node)
                    for node in (edge.source, edge.target)
                    if node.get("kind") == "run"
                )

    if loaded and not keeps_records:
        not_carried |= _BEYOND_THE_GRAPH
    not_carried.update(first_per_edge_id(all_edges)[1])  # empty on a dry run

    if not commit:
        return {
            "loaded": loaded,
            "diverged": 0,
            "committed": False,
            "capsules_scanned": capsules_scanned,
            "skipped_lines": skipped_lines,
            "capsules_unreadable": capsules_unreadable,
            "not_carried": sorted(not_carried),
        }

    all_edges, held = against_target(all_edges, dest_store, stated=stated)
    if unattributed_artifacts(all_edges):
        # The target's earlier record names no capsule, and a store keeps the first.
        not_carried.add("capsule_run_id")
    _write_new(all_edges, dest_store, held)

    diverged = 0
    if validate and all_edges:
        diverged = _run_divergence_check(all_edges, dest_store, run_ids_sample, run_id_set)

    return {
        "loaded": loaded,
        "diverged": diverged,
        "committed": True,
        "capsules_scanned": capsules_scanned,
        "skipped_lines": skipped_lines,
        "capsules_unreadable": capsules_unreadable,
        "not_carried": sorted(not_carried),
    }


# ---------------------------------------------------------------------------
# Deprecated fallback: Parquet-backed migration
# ---------------------------------------------------------------------------


def migrate(
    source_parquet: Path,
    target: AbstractLineageStore,
    validate: bool = True,
    commit: bool = False,
    run_ids_sample: list[str] | None = None,
) -> dict[str, Any]:
    """Migrate edges from a Parquet file to a target lineage store.

    .. deprecated::
        Use :func:`migrate_from_ocs` instead.  Parquet-backed migration is a
        legacy path that does not derive lineage from the authoritative
        ObjectCapsuleStore manifest chain (ADR-0022).  This function will be
        removed in a future release.

    Returns ``{"loaded": int, "diverged": int, "committed": bool, "not_carried":
    list[str]}``. ``not_carried`` names the edge fields that the file does not hold
    (an older file has no columns for them) or that *target* cannot give back, and
    each ``edge_id`` repeated with a different record (the store keeps the first).
    It names ``capsule_run_id`` when an artifact's capsule is in neither the file nor
    *target*. The migration is complete only when it is empty.

    An edge whose ``edge_id`` *target* already holds is compared, not written.

    Raises:
        ValueError: a row lacks an edge id, type or endpoint, or holds an unreadable
                    value; nothing is written.
    """
    warnings.warn(
        "migrate() reads lineage from a Parquet file, which is not the "
        "authoritative source per ADR-0022.  Use migrate_from_ocs() to derive "
        "lineage edges directly from the ObjectCapsuleStore manifest chain. "
        "This fallback will be removed in a future release.",
        DeprecationWarning,
        stacklevel=2,
    )

    table = pq.read_table(str(source_parquet))
    edges: list[LineageEdge] = []
    run_id_set: set[str] = set()
    absent_keys = {
        key for key, column in _OPTIONAL_PARQUET_COLUMNS.items()
        if column not in table.column_names
    }
    # Named by column for the endpoints: the ids are there, the node kinds are not.
    not_carried = {
        _OPTIONAL_PARQUET_COLUMNS[k] if k in ("source", "target") else k for k in absent_keys
    }

    for batch in table.to_batches():
        for i in range(batch.num_rows):
            row = {col: batch.column(col)[i].as_py() for col in batch.schema.names}
            # The divergence check compares the target against these same rows,
            # so a row read as empty strings would be written and then "verified".
            absent = [c for c in _REQUIRED_PARQUET_COLUMNS if not row.get(c)]
            if absent:
                raise ValueError(
                    f"row {len(edges) + 1} has no {', '.join(absent)}: not a lineage "
                    "edge file (nothing was written)"
                )
            # An older writer wrote a line with no confidence as empty text, so
            # in its files (no direction column) the two cannot be told apart.
            if "direction" in absent_keys and row.get("confidence") == "":
                row["confidence"] = None
                not_carried.add("confidence")
            edge = _parquet_row_to_edge(row)
            try:
                require_node_identity(edge.source)
                require_node_identity(edge.target)
            except EmptyLineageIdentityError as exc:
                raise ValueError(f"row {len(edges) + 1}: {exc} (nothing was written)") from exc
            edges.append(edge)
            _note_uncarried(not_carried, _parquet_uncarried(row))
            _note_empty(not_carried, edge)
            run_id_set.add(str(row.get("source_run_id", "")))
            run_id_set.add(str(row.get("target_run_id", "")))

    loaded = len(edges)
    not_carried.update(first_per_edge_id(edges, absent_keys)[1])
    if loaded and not _keeps_records(target):
        not_carried |= _BEYOND_THE_GRAPH
    # A file without the node columns says each endpoint's id, not what it is.
    id_only = absent_keys & {"source", "target"}
    edges, held = against_target(edges, target, id_only=id_only)
    if unattributed_artifacts(edges):
        not_carried.add("capsule_run_id")

    if not commit:
        return {
            "loaded": loaded,
            "diverged": 0,
            "committed": False,
            "not_carried": sorted(not_carried),
        }

    _write_new(edges, target, held)

    diverged = 0
    if validate:
        diverged = _run_divergence_check(
            edges, target, run_ids_sample, run_id_set, skip=absent_keys
        )

    return {
        "loaded": loaded,
        "diverged": diverged,
        "committed": True,
        "not_carried": sorted(not_carried),
    }
