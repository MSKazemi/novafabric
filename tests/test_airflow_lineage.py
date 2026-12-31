"""Join of task attempts to capsules through receipts and the OpenLineage exporter."""

from __future__ import annotations

import hashlib
import json
import shutil
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator, FormatChecker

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


def test_an_unreadable_receipt_withholds_every_match(tmp_path: Path) -> None:
    """It may be the receipt that contradicts the match, as for the gate and the MLflow join."""
    nova = _nova()
    _record(tmp_path, _capsule(tmp_path))
    twice = _capsule(tmp_path, RUN_B)
    _record(tmp_path, twice, replace(ATTEMPT, try_number=2))
    _record(tmp_path, twice, replace(ATTEMPT, try_number=3))
    assert _correlate(tmp_path, nova=nova).rows[0].state == lineage.MATCHED

    stray = tmp_path / "receipts" / "of-another-task"
    stray.mkdir()
    (stray / "junk.json").write_text("{", encoding="utf-8")
    result = _correlate(tmp_path, expected_tries=[4], nova=nova)
    assert result.rejected == 1
    assert result.rows == (
        lineage.Row(1, lineage.UNKNOWN, None, None, (), reason="unreadable_receipt"),
        lineage.Row(2, lineage.AMBIGUOUS, None, None, ()),
        lineage.Row(3, lineage.AMBIGUOUS, None, None, ()),
        lineage.Row(4, lineage.UNKNOWN, None, None, ()),
    )


#: Never edit the published file: a changed facet gets a new version directory and URL.
_FACET_SCHEMA = "0-1-0/NovaFabricAirflowRunFacet.json"
_FACET_SCHEMA_SHA256 = "43cffd9855df91c9f888e1c5a70eb976e23337340336e1d1528b72d563a7c7c8"


def test_the_facet_names_a_schema_file_that_exists_and_describes_it(tmp_path: Path) -> None:
    published = SRC.parent / "schemas" / _FACET_SCHEMA
    content = published.read_bytes()
    assert hashlib.sha256(content).hexdigest() == _FACET_SCHEMA_SHA256
    schema = json.loads(content)
    address, pointer = lineage._SCHEMA_URL.split("#")
    repository = "https://raw.githubusercontent.com/MSKazemi/novafabric/main/"
    assert address == schema["$id"]
    assert address == repository + published.relative_to(SRC.parents[2]).as_posix()
    assert pointer == "/$defs/NovaFabricAirflowRunFacet"

    Draft202012Validator.check_schema(schema)
    validator = Draft202012Validator(schema, format_checker=FormatChecker())
    fields: set[str] = set()
    for number, deployment in enumerate((None, "prod"), start=1):
        attempt = replace(ATTEMPT, try_number=number, deployment=deployment)
        _record(tmp_path, _capsule(tmp_path, (RUN_A, RUN_B)[number - 1]), attempt)
        (receipt,) = receipts.load(
            str(tmp_path / "receipts"), **TASK, deployment=deployment).receipts
        facet = lineage._facet(receipt)
        # Under its key, as in the `facets` of an event.
        validator.validate({lineage.FACET_KEY: facet})
        fields |= facet.keys()
        for key in facet.keys() - {"deployment"}:
            without = {k: v for k, v in facet.items() if k != key}
            assert not validator.is_valid({lineage.FACET_KEY: without}), key
    assert fields == schema["$defs"]["NovaFabricAirflowRunFacet"]["properties"].keys()


def test_mapped_tasks_and_retries_keep_their_own_capsule(tmp_path: Path) -> None:
    nova = _nova()
    runs = {
        (0, 1): "01MAHV03GR9WB4G9YZR1YXFR00", (0, 2): "01MAHV03GR9WB4G9YZR1YXFR02",
        (1, 1): "01MAHV03GR9WB4G9YZR1YXFR10",
    }
    for (index, number), run_id in runs.items():
        _record(tmp_path, _capsule(tmp_path, run_id),
                evidence.Attempt("d", "r", "run", index, number))
    for index, tries in ((0, [1, 2]), (1, [1])):
        rows = _correlate(tmp_path, map_index=index, nova=nova).rows
        assert [(r.try_number, r.state, r.capsule_run_id) for r in rows] == [
            (n, lineage.MATCHED, runs[index, n]) for n in tries]
        for row in rows:
            facet = row.events[0]["run"]["facets"][lineage.FACET_KEY]
            assert (facet["mapIndex"], facet["tryNumber"]) == (index, row.try_number)


# In two pieces, so that no secret scanner reads this file as a leak.
_FAKE = "ghp" + "_" + "a1B2" * 9
_FAKE_APP = "ghs" + "_12345_" + "eyJ" + "a1B2" * 4 + "." + "c3D4" * 4 + "." + "e5F6" * 4
_FAKE_LANGSMITH = [f"lsv2_{kind}" + "_" + "a1B2" * 8 for kind in ("pt", "sk", "tr")]


@pytest.mark.parametrize("run_id", [
    f"rerun {_FAKE}", "sk" + "-" + "a1B2" * 8, "AKIA" + "Z7" * 8,
    "token=abc", "api_key: abc", "postgres://u:" + "pw@db/x", "Bearer " + "abc",
    f"rerun {_FAKE_APP}", *_FAKE_LANGSMITH,
])
def test_a_secret_like_run_id_never_reaches_an_event(tmp_path: Path, run_id: str) -> None:
    attempt = evidence.Attempt("d", run_id, "run", -1, 1)
    _record(tmp_path, _capsule(tmp_path), attempt)
    (row,) = _correlate(tmp_path, dag_run_id=run_id, nova=_nova()).rows
    assert row.state == lineage.MATCHED and len(row.events) == 2
    assert run_id not in json.dumps(row.events)
    for event in row.events:
        facet = event["run"]["facets"][lineage.FACET_KEY]
        assert facet["dagRunId"] == "[REDACTED]" and facet["taskId"] == "run"


@pytest.mark.parametrize("name", [
    "manual__2026-12-24T10:00:00+00:00", "scheduled__2026-12-24T00:00:00.123456+00:00_aB3xYz9Q",
    "refresh_token", "hf_download_model_weights_daily", "task-2026-12-24-nightly-rerun",
    "sk-learn-training-pipeline",
])
def test_ordinary_identifiers_are_kept(name: str) -> None:
    assert lineage._public(name) == name


def test_deployments_do_not_mix_and_an_unknown_one_is_not_joined(tmp_path: Path) -> None:
    nova = _nova()
    for name, run_id in (("a", RUN_A), ("b", RUN_B)):
        _record(tmp_path, _capsule(tmp_path, run_id), replace(ATTEMPT, deployment=name))
    for name, run_id in (("a", RUN_A), ("b", RUN_B)):
        (row,) = _correlate(tmp_path, deployment=name, nova=nova).rows
        assert (row.state, row.capsule_run_id) == (lineage.MATCHED, run_id)
        assert {e["run"]["facets"][lineage.FACET_KEY]["deployment"] for e in row.events} == {name}
    (row,) = _correlate(tmp_path, nova=nova).rows
    assert (row.state, row.events) == (lineage.UNKNOWN, ())
    assert _correlate(tmp_path, deployment="c", nova=nova).rows == ()


PARENT = lineage.ParentRun("0190a5f2-7c1e-7000-8000-000000000001", "airflow-prod", "d")


def test_the_events_name_the_parent_run_that_was_passed(tmp_path: Path) -> None:
    nova = _nova()
    _record(tmp_path, _capsule(tmp_path))
    (plain,) = _correlate(tmp_path, nova=nova).rows
    (row,) = _correlate(tmp_path, parent=PARENT, nova=nova).rows
    assert (plain.parent_linked, row.parent_linked) == (False, True)
    for event, before in zip(row.events, plain.events, strict=True):
        assert "deployment" not in before["run"]["facets"][lineage.FACET_KEY]
        parent = event["run"]["facets"].pop("parent")
        assert parent["run"] == {"runId": PARENT.run_id}
        assert parent["job"] == {"namespace": "airflow-prod", "name": "d"}
        assert event == before  # nothing else changes, the capsule's run id least of all


def test_a_parent_never_replaces_the_capsules_own_or_points_to_itself(tmp_path: Path) -> None:
    nova = _nova()
    capsule = _capsule(tmp_path)
    _record(tmp_path, capsule)
    (plain,) = _correlate(tmp_path, nova=nova).rows
    own = replace(PARENT, run_id=str(plain.openlineage_run_id))
    assert _correlate(tmp_path, parent=own, nova=nova).rows == (plain,)

    replay = _capsule(tmp_path, RUN_B)
    (replay / "lineage.jsonl").write_text(json.dumps(
        {"edge_type": "replayed_from", "target": {"run_id": RUN_A}}) + "\n", encoding="utf-8")
    second = replace(ATTEMPT, try_number=2)
    _record(tmp_path, replay, second)
    row = _correlate(tmp_path, parent=PARENT, nova=nova).rows[1]
    assert (row.state, row.parent_linked) == (lineage.MATCHED, False)
    # The exporter names a replay's parent on the last event only.
    parents = [e["run"]["facets"]["parent"]["run"]["runId"]
               for e in row.events if "parent" in e["run"]["facets"]]
    assert parents == [plain.openlineage_run_id]


def test_each_iteration_of_a_loop_has_its_own_row(tmp_path: Path) -> None:
    loop = evidence.Loop("0198c0de-0000-7000-8000-000000000001", 1, 1)
    for run_id, iteration in ((RUN_A, 1), (RUN_B, 2)):
        _record(tmp_path, _capsule(tmp_path, run_id),
                replace(ATTEMPT, loop=replace(loop, iteration=iteration)))
    rows = _correlate(tmp_path, expected_tries=[1, 2], nova=_nova()).rows
    assert [(r.iteration, r.trajectory, r.try_number, r.state, r.capsule_run_id) for r in rows] == [
        # Try 2 was expected and no iteration has it: one row without an iteration.
        (None, None, 2, lineage.UNKNOWN, None),
        (1, 1, 1, lineage.MATCHED, RUN_A),
        (2, 1, 1, lineage.MATCHED, RUN_B),
    ]


def test_lines_the_exporter_could_not_read_are_named_on_the_row(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path)
    # lineage.jsonl is the one capsule file the OpenLineage exporter reads line by line.
    (capsule / "lineage.jsonl").write_text("{not json\n", encoding="utf-8")
    _record(tmp_path, capsule)
    (row,) = _correlate(tmp_path, nova=_nova()).rows
    assert (row.state, row.unread_files) == (lineage.MATCHED, ("lineage.jsonl",))
    assert str(tmp_path) not in " ".join(row.unread_files)


@pytest.mark.parametrize("changes", [
    {"run_id": "manual__2026-12-24T10:00:00+00:00"}, {"run_id": ""}, {"run_id": None},
    {"run_id": "{0190a5f2-7c1e-7000-8000-000000000001}"}, {"job_namespace": ""}, {"job_name": ""},
])
def test_a_parent_that_is_no_openlineage_run_is_refused(changes: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        replace(PARENT, **changes)
