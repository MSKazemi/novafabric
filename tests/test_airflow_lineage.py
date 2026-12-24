"""Join of task attempts to capsules through receipts and the OpenLineage exporter."""

from __future__ import annotations

import json
import shutil
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

SRC = Path(__file__).resolve().parent.parent / "integrations" / "airflow" / "src"
sys.path.insert(0, str(SRC))

from novafabric_airflow import evidence, lineage, receipts  # noqa: E402

from novafabric.lineage._openlineage import build_events_from_capsule  # noqa: E402

ATTEMPT = evidence.Attempt("d", "r", "run", -1, 1)
TASK: dict[str, Any] = {"dag_id": "d", "dag_run_id": "r", "task_id": "run", "map_index": -1}
RUN_A, RUN_B = "01MAHV03GR9WB4G9YZR1YXFRFF", "01MAHV03GR9WB4G9YZR1YXFRGG"


def _nova() -> str:
    found = shutil.which("nova")
    if found is None:
        pytest.skip("the nova command is not on PATH")
    return found


def _capsule(root: Path, run_id: str = RUN_A) -> Path:
    capsule = root / "capsules" / run_id
    capsule.mkdir(parents=True, exist_ok=True)
    (capsule / "capsule.yaml").write_text(
        f"run_id: {run_id}\ncommand: [python, agent.py]\nexit_code: 0\nstatus: success\n"
        "created_at: '2026-01-01T00:00:00Z'\nfinished_at: '2026-01-01T00:00:01Z'\n",
        encoding="utf-8",
    )
    (root / "receipts").mkdir(exist_ok=True)
    return capsule


def _record(root: Path, capsule: Path, attempt: evidence.Attempt = ATTEMPT) -> None:
    assert receipts.record(
        attempt, str(capsule), str(root / "capsules"), str(root / "receipts")
    )


def _correlate(root: Path, **kwargs: Any) -> lineage.Correlation:
    return lineage.correlate(
        str(root / "receipts"), str(root / "capsules"), **{**TASK, **kwargs}
    )


def test_an_attempt_joins_its_capsule_under_the_exporters_run(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path)
    _record(tmp_path, capsule)
    _record(tmp_path, capsule)  # delivered twice
    (row,) = _correlate(tmp_path, nova=_nova()).rows
    exported = build_events_from_capsule(capsule)

    assert (row.try_number, row.state, row.capsule_run_id) == (1, lineage.MATCHED, RUN_A)
    assert row.openlineage_run_id == exported[0]["run"]["runId"]
    assert [e["eventType"] for e in row.events] == ["START", "COMPLETE"]
    for event, original in zip(row.events, exported, strict=True):
        facet = event["run"]["facets"].pop(lineage.FACET_KEY)
        assert event == original  # same run and job: nothing to count a second time
        assert facet["dagRunId"] == "r" and facet["tryNumber"] == 1
        assert facet["identityTrust"] == "self-reported"
        assert str(tmp_path) not in json.dumps(facet)


def test_a_missing_receipt_or_another_dag_is_unknown(tmp_path: Path) -> None:
    _record(tmp_path, _capsule(tmp_path))
    result = _correlate(tmp_path, dag_id="other", expected_tries=[1])
    assert result.rows == (lineage.Row(1, lineage.UNKNOWN, None, None, ()),)


def test_a_tampered_or_lost_capsule_is_unknown_and_exports_nothing(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path)
    _record(tmp_path, capsule)
    (capsule / "extra").write_text("x", encoding="utf-8")
    (row,) = _correlate(tmp_path).rows
    assert (row.state, row.events) == (lineage.UNKNOWN, ())
    shutil.rmtree(capsule)
    assert _correlate(tmp_path).rows[0].state == lineage.UNKNOWN


def test_no_exporter_is_unknown(tmp_path: Path) -> None:
    _record(tmp_path, _capsule(tmp_path))
    (row,) = _correlate(tmp_path, nova=str(tmp_path / "no-nova")).rows
    assert (row.state, row.events) == (lineage.UNKNOWN, ())


def test_two_capsules_for_one_try_are_ambiguous(tmp_path: Path) -> None:
    _record(tmp_path, _capsule(tmp_path, RUN_A))
    _record(tmp_path, _capsule(tmp_path, RUN_B))
    (row,) = _correlate(tmp_path).rows
    assert row == lineage.Row(1, lineage.AMBIGUOUS, None, None, ())


def test_one_capsule_claimed_by_two_tries_is_counted_for_neither(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path)
    _record(tmp_path, capsule, replace(ATTEMPT, try_number=2))
    _record(tmp_path, capsule)
    rows = _correlate(tmp_path).rows
    assert [(r.try_number, r.state, r.events) for r in rows] == [
        (1, lineage.AMBIGUOUS, ()), (2, lineage.AMBIGUOUS, ()),
    ]


def test_one_capsule_claimed_by_two_tasks_is_counted_for_neither(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path)
    _record(tmp_path, capsule)
    _record(tmp_path, capsule, replace(ATTEMPT, task_id="copy"))
    for task_id in ("run", "copy"):
        (row,) = _correlate(tmp_path, task_id=task_id).rows
        assert row == lineage.Row(1, lineage.AMBIGUOUS, None, None, ())


def test_another_tasks_own_capsule_does_not_make_a_join_ambiguous(tmp_path: Path) -> None:
    _record(tmp_path, _capsule(tmp_path, RUN_A))
    _record(tmp_path, _capsule(tmp_path, RUN_B), replace(ATTEMPT, dag_id="other"))
    (row,) = _correlate(tmp_path, nova=_nova()).rows
    assert (row.state, row.capsule_run_id) == (lineage.MATCHED, RUN_A)


def test_rejected_receipt_files_are_counted(tmp_path: Path) -> None:
    _record(tmp_path, _capsule(tmp_path))
    (path,) = (tmp_path / "receipts").rglob("*.json")
    (path.parent / "junk.json").write_text("{", encoding="utf-8")
    assert _correlate(tmp_path, dag_id="other").rejected == 1
