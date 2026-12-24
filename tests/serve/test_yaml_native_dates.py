"""An unquoted date in ``capsule.yaml`` reads like the quoted one on every read path."""

from __future__ import annotations

import sqlite3
from datetime import date
from pathlib import Path

import pytest

from novafabric._bounded_yaml import safe_load, safe_load_capsule
from novafabric.registry.runs_cache import ensure_runs_cache, index_runs, query_runs
from novafabric.serve.capsule_loader import list_run_summaries
from novafabric.serve.reports import _filter_by_date


def _capsule(base: Path, run_id: str, created: str) -> None:
    (base / run_id).mkdir(parents=True)
    (base / run_id / "capsule.yaml").write_text(
        f"run_id: {run_id}\nstatus: success\ncommand: [x]\ncreated_at: {created}\n",
        encoding="utf-8",
    )


@pytest.mark.parametrize(
    "text", ["2026-07-24", "2026-07-24T10:00:00Z", "2026-07-24 12:00:05+02:00"]
)
def test_unquoted_loads_as_the_quoted_text(text: str) -> None:
    assert safe_load_capsule(f"created_at: {text}") == {"created_at": text}


def test_other_yaml_keeps_native_dates() -> None:
    assert safe_load("effective_from: 2026-07-01") == {"effective_from": date(2026, 7, 1)}


@pytest.mark.parametrize("text", ["2026-02-30", "!!timestamp '2026-13-01'"])
def test_impossible_date_is_still_an_error(text: str) -> None:
    with pytest.raises(ValueError):
        safe_load_capsule(f"created_at: {text}")


def test_mixed_quoting_lists_and_filters_alike_with_and_without_the_index(
    tmp_path: Path,
) -> None:
    caps = tmp_path / "caps"
    _capsule(caps, "a", "2026-07-24T10:00:00Z")
    _capsule(caps, "b", '"2026-07-25T10:00:00Z"')
    _capsule(caps, "c", "2026-07-23")

    listed = list_run_summaries(caps)
    assert [s["run_id"] for s in listed] == ["b", "a", "c"]
    assert [s["created_at"] for s in listed] == [
        "2026-07-25T10:00:00Z",
        "2026-07-24T10:00:00Z",
        "2026-07-23",
    ]
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    ensure_runs_cache(conn)
    index_runs(caps, conn)
    indexed, _ = query_runs(conn, since="2026-07-24", until="2026-07-24")
    assert [r["run_id"] for r in indexed] == ["a"]
    rows = _filter_by_date(listed, "2026-07-24", "2026-07-24")
    assert [r["run_id"] for r in rows] == ["a"]
