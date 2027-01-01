"""Read-only join of task attempts, capsules and MLflow receipts. No Airflow, no MLflow."""

from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict, replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

SRC = Path(__file__).resolve().parent.parent / "integrations" / "airflow" / "src"
sys.path.insert(0, str(SRC))

from novafabric_airflow import completeness, evidence, mlflow_join, receipts  # noqa: E402

from novafabric.interop.mlflow_link import link_run  # noqa: E402

ATTEMPT = evidence.Attempt("d", "r", "run", -1, 1)
TASK: dict[str, Any] = {"dag_id": "d", "dag_run_id": "r", "task_id": "run", "map_index": -1}
RUN_A, RUN_B = "01MAHV03GR9WB4G9YZR1YXFRFF", "01MAHV03GR9WB4G9YZR1YXFRGG"
MLRUN, OTHER_MLRUN = "a" * 32, "b" * 32


class _Tracking:
    """The two client methods ``link_run`` uses, over one in-memory tag store."""

    def __init__(self) -> None:
        self.tags: dict[str, dict[str, str]] = {}

    def get_run(self, run_id: str) -> Any:
        return SimpleNamespace(
            data=SimpleNamespace(tags=dict(self.tags.get(run_id, {}))),
            info=SimpleNamespace(status="FINISHED", lifecycle_stage="active"),
        )

    def set_tag(self, run_id: str, key: str, value: Any) -> None:
        self.tags.setdefault(run_id, {})[key] = value


def _capsule(root: Path, run_id: str = RUN_A, attempt: str = "one") -> Path:
    capsule = root / attempt / run_id
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text(f"run_id: {run_id}\n", encoding="utf-8")
    return capsule


def _roots(tmp_path: Path) -> tuple[Path, Path]:
    capsules, store = tmp_path / "capsules", tmp_path / "receipts"
    capsules.mkdir()
    store.mkdir()
    return capsules, store


def _record(
    store: Path, capsules: Path, capsule: Path, attempt: evidence.Attempt = ATTEMPT
) -> None:
    assert receipts.record(attempt, str(capsule), str(capsules), str(store)) is not None


def _link(
    capsule: Path, run: str = MLRUN, client: _Tracking | None = None, **kwargs: Any
) -> dict[str, Any]:
    kwargs.setdefault("dry_run", False)
    receipt = link_run(capsule, run, client=client or _Tracking(), **kwargs)
    return receipt.model_dump(mode="json")


def _join(
    store: Path, capsules: Path, mlflow: list[Any], **kwargs: Any
) -> mlflow_join.Report:
    return mlflow_join.join(str(store), str(capsules), mlflow, **TASK, **kwargs)


def _only(report: mlflow_join.Report) -> tuple[str, str | None]:
    (row,) = report.rows
    if row.state != mlflow_join.JOINED:
        assert (row.capsule_run_id, row.mlflow_run_id, row.capsule_digest) == (None,) * 3
    return row.state, row.reason


def test_a_confirmed_link_joins_and_a_repeated_delivery_changes_nothing(
    tmp_path: Path,
) -> None:
    capsules, store = _roots(tmp_path)
    capsule = _capsule(capsules)
    _record(store, capsules, capsule)
    _record(store, capsules, capsule)
    client = _Tracking()
    first = _link(capsule, client=client)
    again = _link(capsule, client=client)
    assert (first["status"], again["status"]) == ("published", "already_linked")

    report = _join(store, capsules, [first, again, first])

    assert _only(report) == (mlflow_join.JOINED, None)
    row = report.rows[0]
    assert (row.try_number, row.capsule_run_id, row.mlflow_run_id) == (1, RUN_A, MLRUN)
    assert row.capsule_digest == first["capsule_digest"]


def test_missing_links_are_unknown(tmp_path: Path) -> None:
    capsules, store = _roots(tmp_path)
    capsule = _capsule(capsules)
    assert _join(store, capsules, []).rows == ()
    assert _only(_join(store, capsules, [_link(capsule)], expected_tries=[1])) == (
        mlflow_join.UNKNOWN, "no_airflow_receipt",
    )

    _record(store, capsules, capsule)

    assert _only(_join(store, capsules, [])) == (mlflow_join.UNKNOWN, "no_mlflow_receipt")
    offline = link_run(capsule, MLRUN).model_dump(mode="json")
    assert _only(_join(store, capsules, [offline])) == (
        mlflow_join.UNKNOWN, "mlflow_not_confirmed",
    )
    assert _only(_join(store, capsules, [_link(capsule, dry_run=True)])) == (
        mlflow_join.UNKNOWN, "mlflow_not_confirmed",
    )


def _published(capsule: Path, status: str = "published", **fields: Any) -> dict[str, Any]:
    return {
        "schema_version": "0.1.0", "status": status, "mlflow_run_id": MLRUN, "experiment_id": "1",
        "capsule_run_id": capsule.name, "capsule_digest": receipts.capsule_digest(capsule),
        **fields,
    }


def test_a_publish_receipt_joins_too(tmp_path: Path) -> None:
    capsules, store = _roots(tmp_path)
    capsule = _capsule(capsules)
    _record(store, capsules, capsule)
    for receipt in (
        _published(capsule), _published(capsule, "already_published", matching_runs=1),
    ):
        assert _only(_join(store, capsules, [receipt])) == (mlflow_join.JOINED, None)


def test_one_of_several_mlflow_runs_is_never_picked(tmp_path: Path) -> None:
    capsules, store = _roots(tmp_path)
    capsule = _capsule(capsules)
    _record(store, capsules, capsule)
    uncounted = _published(capsule, "already_published")
    assert _only(_join(store, capsules, [uncounted])) == (
        mlflow_join.UNKNOWN, "mlflow_not_confirmed",
    )
    # The run that this capsule was published to is known from the first receipt.
    assert _only(_join(store, capsules, [_published(capsule), uncounted]))[0] == "JOINED"

    two = _published(capsule, "already_published", matching_runs=2)
    for supplied in ([two], [_published(capsule), two]):
        assert _only(_join(store, capsules, supplied)) == (
            mlflow_join.CONFLICT, "several_mlflow_runs",
        )
    for count in (0, True, "2", 1.0):
        bad = _published(capsule, "already_published", matching_runs=count)
        assert _only(_join(store, capsules, [_published(capsule), bad])) == (
            mlflow_join.UNKNOWN, "unreadable_receipt",
        )


def test_conflicting_mlflow_claims_are_never_joined(tmp_path: Path) -> None:
    capsules, store = _roots(tmp_path)
    capsule = _capsule(capsules)
    other = _capsule(capsules, RUN_B, "two")
    _record(store, capsules, capsule)
    good = _link(capsule)
    cases = {
        "several_mlflow_runs": [good, _link(capsule, OTHER_MLRUN)],
        "mlflow_conflict": [good, {**good, "status": "conflict"}],
        "digest_differs": [good, {**good, "capsule_digest": "sha256:" + "0" * 64}],
        "mlflow_run_shared": [good, _link(other)],
    }
    for reason, supplied in cases.items():
        assert _only(_join(store, capsules, supplied)) == (mlflow_join.CONFLICT, reason)


def test_retries_keep_their_own_capsule_and_mlflow_run(tmp_path: Path) -> None:
    capsules, store = _roots(tmp_path)
    first, second = _capsule(capsules), _capsule(capsules, RUN_B, "two")
    _record(store, capsules, first)
    _record(store, capsules, second, replace(ATTEMPT, try_number=2))

    report = _join(store, capsules, [_link(second, OTHER_MLRUN), _link(first)])

    assert [(r.try_number, r.state, r.capsule_run_id, r.mlflow_run_id)
            for r in report.rows] == [
        (1, mlflow_join.JOINED, RUN_A, MLRUN),
        (2, mlflow_join.JOINED, RUN_B, OTHER_MLRUN),
    ]


def test_conflicting_airflow_receipts_are_never_joined(tmp_path: Path) -> None:
    capsules, store = _roots(tmp_path)
    first, second = _capsule(capsules), _capsule(capsules, RUN_B, "two")
    linked = [_link(first), _link(second, OTHER_MLRUN)]
    _record(store, capsules, first)
    _record(store, capsules, second)  # a second capsule for the same try
    assert _only(_join(store, capsules, linked)) == (
        mlflow_join.CONFLICT, "several_capsules",
    )


def test_a_capsule_claimed_by_a_backfill_run_is_a_conflict(tmp_path: Path) -> None:
    capsules, store = _roots(tmp_path)
    capsule = _capsule(capsules)
    _record(store, capsules, capsule)
    _record(store, capsules, capsule, replace(ATTEMPT, dag_run_id="backfill"))
    assert _only(_join(store, capsules, [_link(capsule)])) == (
        mlflow_join.CONFLICT, "capsule_claimed_twice",
    )


def test_a_changed_or_removed_capsule_is_never_joined(tmp_path: Path) -> None:
    capsules, store = _roots(tmp_path)
    capsule = _capsule(capsules)
    _record(store, capsules, capsule)
    linked = [_link(capsule)]
    (capsule / "added.txt").write_text("x", encoding="utf-8")
    assert _only(_join(store, capsules, linked)) == (mlflow_join.CONFLICT, "capsule_changed")
    for path in capsule.iterdir():
        path.unlink()
    capsule.rmdir()
    assert _only(_join(store, capsules, linked)) == (
        mlflow_join.UNKNOWN, "capsule_unavailable",
    )


def test_an_unreadable_receipt_of_either_kind_withholds_the_join(tmp_path: Path) -> None:
    capsules, store = _roots(tmp_path)
    capsule = _capsule(capsules)
    _record(store, capsules, capsule)
    good = _link(capsule)
    for bad in (None, {}, {**good, "mlflow_run_id": "https://u:p@host/x"},
                {**good, "mlflow_run_id": None}, {**good, "schema_version": "9"}):
        report = _join(store, capsules, [good, bad])
        assert _only(report) == (mlflow_join.UNKNOWN, "unreadable_receipt")
        assert report.rejected_mlflow == 1

    directory = next(store.iterdir())
    (directory / "junk.json").write_text("{", encoding="utf-8")
    report = _join(store, capsules, [good])
    assert _only(report) == (mlflow_join.UNKNOWN, "unreadable_receipt")
    assert report.rejected_airflow == 1


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a directory of any mode")
@pytest.mark.parametrize("another_try", [True, False])
def test_a_receipt_directory_that_cannot_be_listed_is_an_error(
    tmp_path: Path, another_try: bool
) -> None:
    capsules, store = _roots(tmp_path)
    capsule = _capsule(capsules)
    _record(store, capsules, capsule)
    linked = [_link(capsule)]
    assert _only(_join(store, capsules, linked))[0] == mlflow_join.JOINED
    # Another try has a receipt, or another task claims the same capsule.
    if another_try:
        _record(store, capsules, _capsule(capsules, RUN_B, "two"), replace(ATTEMPT, try_number=2))
    else:
        _record(store, capsules, capsule, replace(ATTEMPT, task_id="other"))
    (other,) = [
        d for d in store.iterdir() if d.name != ATTEMPT.directory_name()
    ]
    other.chmod(0)
    try:
        with pytest.raises(PermissionError):
            _join(store, capsules, linked)
    finally:
        other.chmod(0o700)


def test_a_stray_file_in_the_store_is_no_directory(tmp_path: Path) -> None:
    capsules, store = _roots(tmp_path)
    capsule = _capsule(capsules)
    _record(store, capsules, capsule)
    (store / "notes.txt").write_text("x", encoding="utf-8")
    assert _only(_join(store, capsules, [_link(capsule)]))[0] == mlflow_join.JOINED


def test_no_tracking_uri_or_credential_reaches_the_report(tmp_path: Path) -> None:
    capsules, store = _roots(tmp_path)
    capsule = _capsule(capsules)
    _record(store, capsules, capsule)
    secret = "hunter" + "2secret"
    hand_edited = {**_link(capsule), "mlflow_source": f"https://u:{secret}@host/"}
    report = _join(store, capsules, [hand_edited])
    assert report.rows[0].state == mlflow_join.JOINED
    text = json.dumps(asdict(report))
    assert secret not in text and "host" not in text


def test_only_receipts_of_the_named_deployment_are_joined(tmp_path: Path) -> None:
    capsules, store = _roots(tmp_path)
    capsule = _capsule(capsules)
    _record(store, capsules, capsule, replace(ATTEMPT, deployment="a"))
    link = _link(capsule)
    assert _only(_join(store, capsules, [link], deployment="a")) == ("JOINED", None)
    assert _join(store, capsules, [link], deployment="b").rows == ()
    assert _only(_join(store, capsules, [link])) == ("UNKNOWN", "deployment_unknown")


def _run_ids(n: int) -> str:
    return RUN_A[:-1] + "ABCDEFGH"[n]


def _join_run(
    store: Path, capsules: Path, mlflow: list[Any], **kwargs: Any
) -> dict[tuple[str, int, int], tuple[str, str | None]]:
    kwargs = {"dag_id": "d", "dag_run_id": "r", **kwargs}
    report = mlflow_join.join_run(str(store), str(capsules), mlflow, **kwargs)
    assert report.missing_tries_checked is (kwargs.get("states") is not None)
    return {
        (t.task_id, t.map_index, t.row.try_number): (t.row.state, t.row.reason or
                                                     t.row.mlflow_run_id)
        for t in report.rows
    }


def test_a_whole_run_keeps_tries_map_indexes_and_backfills_apart(tmp_path: Path) -> None:
    capsules, store = _roots(tmp_path)
    attempts = [
        ATTEMPT, replace(ATTEMPT, try_number=2),
        replace(ATTEMPT, task_id="mapped", map_index=0),
        replace(ATTEMPT, task_id="mapped", map_index=1),
        replace(ATTEMPT, dag_run_id="backfill"),
        replace(ATTEMPT, dag_id="other", task_id="failed"),
    ]
    linked = []
    for n, attempt in enumerate(attempts):
        capsule = _capsule(capsules, _run_ids(n), f"c{n}")
        _record(store, capsules, capsule, attempt)
        linked.append(_link(capsule, str(n) * 32))

    assert _join_run(store, capsules, linked) == {
        ("run", -1, 1): ("JOINED", "0" * 32), ("run", -1, 2): ("JOINED", "1" * 32),
        ("mapped", 0, 1): ("JOINED", "2" * 32), ("mapped", 1, 1): ("JOINED", "3" * 32),
    }
    assert _join_run(store, capsules, linked, dag_run_id="backfill") == {
        ("run", -1, 1): ("JOINED", "4" * 32),
    }
    # Two map indexes with the same MLflow run: neither is preferred.
    third = capsules / "c3" / _run_ids(3)
    rows = _join_run(store, capsules, [*linked[:3], _link(third, "2" * 32)])
    assert {rows["mapped", i, 1] for i in (0, 1)} == {("CONFLICT", "mlflow_run_shared")}
    assert rows["run", -1, 1] == ("JOINED", "0" * 32)


def test_the_schedulers_list_shows_the_tries_that_left_nothing(tmp_path: Path) -> None:
    capsules, store = _roots(tmp_path)
    capsule = _capsule(capsules)
    _record(store, capsules, capsule, replace(ATTEMPT, try_number=2))
    states = [
        completeness.TaskState("run", -1, 3, "failed"),
        completeness.TaskState("never_started", -1, 0, "upstream_failed"),
    ]
    joined = {("run", -1, 2): ("JOINED", MLRUN)}
    missing = ("UNKNOWN", "no_airflow_receipt")
    assert _join_run(store, capsules, [_link(capsule)]) == joined
    assert _join_run(store, capsules, [_link(capsule)], states=states) == {
        ("run", -1, 1): missing, **joined, ("run", -1, 3): missing,
    }


@pytest.mark.parametrize("told_by", ["scheduler", "receipt", "receipt of no deployment"])
def test_missing_tries_of_a_task_loop_are_not_called_checked(
    tmp_path: Path, told_by: str
) -> None:
    """The rows do not tell iterations apart: one iteration's try hides another's."""
    capsules, store = _roots(tmp_path)
    capsule = _capsule(capsules)
    loop = None if told_by == "scheduler" else evidence.Loop(
        "0198c0de-0000-7000-8000-000000000001", 1, 1)
    _record(store, capsules, capsule, replace(ATTEMPT, loop=loop))
    # The last iteration listed has fewer tries than the one before.
    tries = ((1, 3), (2, 1)) if told_by == "scheduler" else ((None, 1),)
    states = [completeness.TaskState("run", -1, n, "success", i) for i, n in tries]
    report = mlflow_join.join_run(
        str(store), str(capsules), [_link(capsule)], dag_id="d", dag_run_id="r", states=states,
        deployment="a" if told_by.endswith("deployment") else None)
    assert report.missing_tries_checked is False
    if told_by == "scheduler":
        assert [r.row.try_number for r in report.rows] == [1, 2, 3]


def test_each_iteration_of_a_loop_joins_its_own_mlflow_run(tmp_path: Path) -> None:
    capsules, store = _roots(tmp_path)
    loop = evidence.Loop("0198c0de-0000-7000-8000-000000000001", 1, 1)
    links = []
    for iteration, mlflow_run in ((1, MLRUN), (2, OTHER_MLRUN)):
        capsule = _capsule(capsules, _run_ids(iteration), f"i{iteration}")
        _record(store, capsules, capsule,
                replace(ATTEMPT, loop=replace(loop, iteration=iteration)))
        links.append(_link(capsule, mlflow_run))
    states = [completeness.TaskState("run", -1, 1, "success", i) for i in (1, 2, 3)]

    run = mlflow_join.join_run(
        str(store), str(capsules), links, dag_id="d", dag_run_id="r", states=states)

    assert [(t.row.iteration, t.row.state, t.row.mlflow_run_id) for t in run.rows] == [
        (1, "JOINED", MLRUN), (2, "JOINED", OTHER_MLRUN), (3, "UNKNOWN", None)]
    assert run.missing_tries_checked is False


def test_a_whole_run_and_a_single_task_give_the_same_rows(tmp_path: Path) -> None:
    capsules, store = _roots(tmp_path)
    first, second, shared = (_capsule(capsules, _run_ids(n), f"c{n}") for n in range(3))
    _record(store, capsules, first)
    _record(store, capsules, second)  # two capsules for one try
    _record(store, capsules, shared, replace(ATTEMPT, try_number=2))
    _record(store, capsules, shared, replace(ATTEMPT, dag_id="other"))
    _record(store, capsules, _capsule(capsules, _run_ids(3), "c3"),
            replace(ATTEMPT, try_number=3, deployment="a"))
    links = [_link(first), _link(shared, OTHER_MLRUN)]

    run = mlflow_join.join_run(str(store), str(capsules), links, dag_id="d", dag_run_id="r")

    assert tuple(t.row for t in run.rows) == _join(store, capsules, links).rows
    assert [(t.row.state, t.row.reason) for t in run.rows] == [
        ("CONFLICT", "several_capsules"), ("CONFLICT", "capsule_claimed_twice"),
        ("UNKNOWN", "deployment_unknown"),
    ]


def test_one_unreadable_receipt_withholds_every_join_of_the_run(tmp_path: Path) -> None:
    capsules, store = _roots(tmp_path)
    capsule = _capsule(capsules)
    _record(store, capsules, capsule)
    rows = _join_run(store, capsules, [_link(capsule), {}])
    assert rows == {("run", -1, 1): ("UNKNOWN", "unreadable_receipt")}
    with pytest.raises(ValueError, match="deployment is empty"):
        _join_run(store, capsules, [], deployment="")
