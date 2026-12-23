"""``migrate_from_ocs`` reports what it could not read instead of omitting it silently.

A ``lineage.jsonl`` line that was valid JSON but not an object raised
``AttributeError``; the capsule reader's catch-all turned that into "no lineage",
so every other edge of the capsule was dropped too. A capsule that was not a ZIP
was dropped the same way. The result still said ``committed: True`` with a
``loaded`` count missing those edges, and the divergence check (which compares
the target against the same parsed edges) could not notice.
"""
from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path
from unittest.mock import MagicMock

from novafabric.lineage.backends.sqlite import SqliteLineageStore
from novafabric.lineage.migration.kit import (
    _edges_from_capsule_bytes,
    _edges_from_lineage_jsonl,
    _read_capsule_lineage,
    migrate_from_ocs,
)


def _edge(i: int) -> dict[str, object]:
    return {
        "edge_id": f"e-{i}",
        "edge_type": "replayed_from",
        "source": {"kind": "run", "run_id": f"run-{i}"},
        "target": {"kind": "run", "run_id": f"run-{i}-orig"},
        "confidence": "declared",
        "capsule_run_id": f"run-{i}",
        "schema_version": "0.1.0",
        "created_at": "2026-01-01T00:00:00Z",
    }


def _zip(lineage: str | None) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("capsule.yaml", "run_id: r\n")
        if lineage is not None:
            zf.writestr("lineage.jsonl", lineage)
    return buf.getvalue()


def _ocs(capsules: dict[str, bytes]) -> MagicMock:
    """One capsule per run_id, at uri ``<run_id>.zip``."""
    ocs = MagicMock()
    ocs.list_capsules.side_effect = lambda tenant, run_id: [f"{run_id}.zip"]
    ocs.get_capsule.side_effect = lambda tenant, run_id, capsule_uri: capsules[run_id]
    return ocs


def _lines(*items: object) -> str:
    return "".join((i if isinstance(i, str) else json.dumps(i)) + "\n" for i in items)


# ── a bad line costs that line only ──────────────────────────────────────


def test_a_non_object_line_keeps_the_capsules_other_edges() -> None:
    data = _lines(_edge(1), "123", _edge(2))
    assert [e.edge_id for e in _edges_from_lineage_jsonl(data, "c")] == ["e-1", "e-2"]


def test_a_non_object_line_in_an_archive_keeps_the_other_edges() -> None:
    capsule = _zip(_lines(_edge(1), "[1, 2]", _edge(2)))
    assert len(_edges_from_capsule_bytes(capsule, "c")) == 2


def test_a_source_that_is_not_an_object_is_skipped() -> None:
    bad = {**_edge(3), "source": "run-3"}
    assert [e.edge_id for e in _edges_from_lineage_jsonl(_lines(bad, _edge(4)), "c")] == ["e-4"]


def test_a_consumed_edge_with_a_non_object_artifact_ref_costs_its_line_only() -> None:
    def consumed(i: int, artifact_ref: object) -> dict[str, object]:
        target = {"kind": "artifact", "artifact_ref": artifact_ref}
        return {**_edge(i), "edge_type": "consumed", "target": target}

    good = {"capsule_run_id": "r", "path": "p"}
    data = _lines(consumed(1, good), consumed(2, "p"), _edge(3))
    edges, skipped, readable = _read_capsule_lineage(_zip(data), "c")
    assert [e.edge_id for e in edges] == ["e-1", "e-3"]
    assert (skipped, readable) == (1, True)


# ── the result names what is missing ─────────────────────────────────────


def test_skipped_lines_and_unreadable_capsules_are_reported(tmp_path: Path) -> None:
    ocs = _ocs(
        {
            "run-ok": _zip(_lines(_edge(1))),
            "run-mixed": _zip(_lines(_edge(2), "null", "not json")),
            "run-broken": b"not a zip archive",
        }
    )
    result = migrate_from_ocs(
        ocs=ocs,
        tenant="t",
        dest_store=SqliteLineageStore(db_path=tmp_path / "t.db"),
        run_ids=["run-ok", "run-mixed", "run-broken"],
        validate=False,
        commit=False,
    )
    assert result["loaded"] == 2
    assert result["capsules_scanned"] == 3
    assert result["skipped_lines"] == 2
    assert result["capsules_unreadable"] == ["run-broken:run-broken.zip"]


def test_a_capsule_without_lineage_is_not_unreadable(tmp_path: Path) -> None:
    result = migrate_from_ocs(
        ocs=_ocs({"run-empty": _zip(None)}),
        tenant="t",
        dest_store=SqliteLineageStore(db_path=tmp_path / "t.db"),
        run_ids=["run-empty"],
        validate=False,
        commit=False,
    )
    assert result["loaded"] == 0
    assert result["capsules_unreadable"] == []
    assert result["skipped_lines"] == 0


def test_a_clean_committed_migration_reports_zero_skips(tmp_path: Path) -> None:
    result = migrate_from_ocs(
        ocs=_ocs({"run-1": _zip(_lines(_edge(1)))}),
        tenant="t",
        dest_store=SqliteLineageStore(db_path=tmp_path / "t.db"),
        run_ids=["run-1"],
        validate=False,
        commit=True,
    )
    assert result["committed"] is True
    assert (result["skipped_lines"], result["capsules_unreadable"]) == (0, [])


def test_empty_run_ids_result_carries_the_new_keys(tmp_path: Path) -> None:
    result = migrate_from_ocs(
        ocs=MagicMock(),
        tenant="t",
        dest_store=SqliteLineageStore(db_path=tmp_path / "t.db"),
        run_ids=[],
    )
    assert (result["skipped_lines"], result["capsules_unreadable"]) == (0, [])
