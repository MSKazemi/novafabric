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

from novafabric_airflow import evidence, mlflow_join, receipts  # noqa: E402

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


def test_a_publish_receipt_joins_too(tmp_path: Path) -> None:
    capsules, store = _roots(tmp_path)
    capsule = _capsule(capsules)
    _record(store, capsules, capsule)
    linked = _link(capsule)
    for status in ("published", "already_published"):
        published = {
            "schema_version": "0.1.0", "status": status, "mlflow_run_id": MLRUN,
            "capsule_run_id": RUN_A, "capsule_digest": linked["capsule_digest"],
            "experiment_id": "1",
        }
        assert _only(_join(store, capsules, [published]))[0] == mlflow_join.JOINED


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
