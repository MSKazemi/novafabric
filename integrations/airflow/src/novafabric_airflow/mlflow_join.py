"""Whether a task try, a capsule and an MLflow run refer to each other (experimental).

No Airflow, MLflow or NovaFabric import, no network, and nothing is written.

The edges are receipts that already exist: the correlation receipt names the try
and the capsule, and an MLflow link or publish receipt names the capsule and the
MLflow run. Both are unsigned, so ``JOINED`` means that the receipts agree with
each other and with the capsule on disk. It is not proof of what ran, and it is
not the state of the MLflow tags now.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace

from novafabric_airflow import receipts
from novafabric_airflow.completeness import TaskState

JOINED = "JOINED"
UNKNOWN = "UNKNOWN"
CONFLICT = "CONFLICT"

#: The statuses under which the MLflow run was seen to carry the capsule's tags.
_CONFIRMED = frozenset({"published", "already_linked", "already_published"})
_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,128}")
_DIGEST_RE = re.compile(r"sha256:[0-9a-f]{64}")


@dataclass(frozen=True)
class Row:
    """One try. The identifiers are set only if ``JOINED``, the reason only if not.

    In a task loop a row is one try of one iteration.
    """

    try_number: int
    state: str
    reason: str | None = None
    capsule_run_id: str | None = None
    mlflow_run_id: str | None = None
    capsule_digest: str | None = None
    iteration: int | None = None
    """The loop iteration, from 1. None outside a task loop, or if it is not known."""
    trajectory: int | None = None
    """1, and more after a rerun replaced iterations of the loop. None as ``iteration``."""


@dataclass(frozen=True)
class Report:
    rows: tuple[Row, ...]
    """Ordered by loop iteration, rerun and try number."""
    rejected_airflow: int
    """Files anywhere in the receipt store that are not correlation receipts."""
    rejected_mlflow: int
    """Supplied values that are not MLflow link or publish receipts."""


@dataclass(frozen=True)
class TaskRow:
    """One try of one task instance of the DAG run."""

    task_id: str
    map_index: int
    row: Row


@dataclass(frozen=True)
class RunReport:
    rows: tuple[TaskRow, ...]
    """Ordered by task, map index, loop iteration, rerun and try number."""
    missing_tries_checked: bool
    """False without the scheduler's list, or if a task ran in a task loop: a rerun of a
    loop replaces iterations, and a receipt of the replaced one can hide a missing try."""
    rejected_airflow: int
    """As in :class:`Report`."""
    rejected_mlflow: int


@dataclass(frozen=True)
class _Claim:
    """The fields of an MLflow receipt that the join reads; the rest is ignored."""

    status: str
    capsule_run_id: str
    capsule_digest: str
    mlflow_run_id: str | None
    matching_runs: int | None

    @property
    def confirmed(self) -> bool:
        """The MLflow run was seen to carry the capsule's tags, and was not one of several.

        ``already_published`` names a run that a search returned. Without the count,
        which older receipts lack, there may have been others.
        """
        if self.status == "already_published" and self.matching_runs is None:
            return False
        return self.status in _CONFIRMED


@dataclass(frozen=True)
class _Claims:
    """Every readable MLflow receipt, by capsule run id."""

    by_capsule: Mapping[str, list[_Claim]]
    capsules_of: Mapping[str, set[str]]
    """The capsule run ids that an MLflow run was seen to carry."""
    rejected: int


def _claims(values: Iterable[object]) -> _Claims:
    by_capsule: defaultdict[str, list[_Claim]] = defaultdict(list)
    capsules_of: defaultdict[str, set[str]] = defaultdict(set)
    rejected = 0
    for value in values:
        claim = _claim(value)
        if claim is None:
            rejected += 1
            continue
        by_capsule[claim.capsule_run_id].append(claim)
        if claim.status in _CONFIRMED and claim.mlflow_run_id is not None:
            capsules_of[claim.mlflow_run_id].add(claim.capsule_run_id)
    return _Claims(by_capsule, capsules_of, rejected)


def _claim(value: object) -> _Claim | None:
    if not isinstance(value, Mapping) or value.get("schema_version") != "0.1.0":
        return None
    status, run_id = value.get("status"), value.get("capsule_run_id")
    digest, mlflow_run_id = value.get("capsule_digest"), value.get("mlflow_run_id")
    if not (
        isinstance(status, str)
        and isinstance(run_id, str) and _ID_RE.fullmatch(run_id)
        and isinstance(digest, str) and _DIGEST_RE.fullmatch(digest)
    ):
        return None
    if mlflow_run_id is None:
        if status in _CONFIRMED:
            return None
    elif not (isinstance(mlflow_run_id, str) and _ID_RE.fullmatch(mlflow_run_id)):
        return None
    matching = value.get("matching_runs")
    if matching is not None and (type(matching) is not int or matching < 1):
        return None
    return _Claim(status, run_id, digest, mlflow_run_id, matching)


def join(
    receipt_root: str,
    capsule_root: str,
    mlflow_receipts: Iterable[object],
    *,
    dag_id: str,
    dag_run_id: str,
    task_id: str,
    map_index: int,
    deployment: str | None = None,
    expected_tries: Iterable[int] = (),
) -> Report:
    """One row for every try with a receipt, and for every one of *expected_tries*.

    *mlflow_receipts* are the parsed JSON objects of MLflow link or publish
    receipts. Supply all you have: a contradiction in one that is left out cannot
    be seen. A receipt of either kind that cannot be read might be the
    contradicting one, so it leaves no row ``JOINED``. *deployment* works as in
    :func:`receipts.load`; a try with a receipt of an unknown one is ``UNKNOWN``.

    Raises:
        OSError: *receipt_root*, or a directory in it, cannot be listed.
    """
    loaded = receipts.load(
        receipt_root, dag_id=dag_id, dag_run_id=dag_run_id,
        task_id=task_id, map_index=map_index, deployment=deployment,
    )
    claims = _claims(mlflow_receipts)
    rows = _rows(loaded, capsule_root, claims, ((None, n) for n in expected_tries))
    return Report(tuple(rows), loaded.rejected, claims.rejected)


def join_run(
    receipt_root: str,
    capsule_root: str,
    mlflow_receipts: Iterable[object],
    *,
    dag_id: str,
    dag_run_id: str,
    deployment: str | None = None,
    states: Iterable[TaskState] | None = None,
) -> RunReport:
    """The rows of :func:`join` for every task instance of one DAG run.

    *states* is the scheduler's own list, from
    :func:`novafabric_airflow.completeness.task_states`. A task instance it reports at
    try 3 gets a row for each of the tries 1 to 3, so a try that left no receipt is
    shown as ``UNKNOWN``; that includes a task that was never meant to be captured.
    Without it, or if ``task_states`` returned ``None``, only tries with a receipt have
    a row and ``missing_tries_checked`` is false. In a task loop each reported iteration
    gets its own tries, but ``missing_tries_checked`` is false too: the list does not say
    which rerun of the loop a receipt is of.

    Raises:
        ValueError: *deployment* is empty.
        OSError: as for :func:`join`.
    """
    tasks, rejected = receipts.load_tasks(
        receipt_root, dag_id=dag_id, dag_run_id=dag_run_id, deployment=deployment
    )
    claims = _claims(mlflow_receipts)
    listed = None if states is None else tuple(states)
    expected: defaultdict[tuple[str, int], set[tuple[int | None, int]]] = defaultdict(set)
    for state in listed or ():
        expected[state.task_id, state.map_index].update(
            (state.iteration, number) for number in range(1, state.try_number + 1)
        )
    in_loop = any(s.iteration is not None for s in listed or ()) or any(
        r.loop is not None
        for loaded in tasks.values()
        for r in (*loaded.receipts, *loaded.unknown_deployment)
    )
    nothing = receipts.Loaded((), rejected, ())
    rows = [
        TaskRow(*key, row)
        for key in sorted({*tasks, *expected})
        for row in _rows(
            tasks.get(key, nothing), capsule_root, claims, expected.get(key, set())
        )
    ]
    checked = listed is not None and not in_loop
    return RunReport(tuple(rows), checked, rejected, claims.rejected)


def _rows(
    loaded: receipts.Loaded,
    capsule_root: str,
    claims: _Claims,
    expected: Iterable[tuple[int | None, int]],
) -> list[Row]:
    """One row per position with a receipt, and per expected ``(iteration, try)`` without.

    An expected try without an iteration is covered by a receipt of any iteration.
    """
    unclear = {receipts.position(r) for r in loaded.unknown_deployment}
    tries = Counter(r.capsule_run_id for r in loaded.receipts)
    by_position = {receipts.position(r): r for r in loaded.receipts}
    conflicting = receipts.conflicts(loaded.receipts)
    seen = {*by_position, *unclear}
    covered = {(loop.iteration if loop else None, number) for loop, number in seen}
    numbers = {number for _, number in seen}
    missing = {
        (iteration, number)
        for iteration, number in expected
        if ((number not in numbers) if iteration is None
            else (iteration, number) not in covered and (None, number) not in covered)
    }
    wanted: list[tuple[tuple[int, int, str, int], receipts.Position, int | None]] = [
        (receipts.position_order(where), where, None) for where in seen
    ]
    wanted += [
        ((iteration or 0, 0, "", number), (None, number), iteration)
        for iteration, number in missing
    ]

    rows = []
    for _, where, iteration in sorted(wanted, key=lambda w: (w[0], w[2] or 0)):
        loop, number = where
        receipt = None if iteration is not None else by_position.get(where)
        if iteration is None and where in unclear:
            row = Row(number, UNKNOWN, "deployment_unknown")
        elif receipt is None:
            row = Row(number, UNKNOWN, "no_airflow_receipt")
        elif where in conflicting:
            row = Row(number, CONFLICT, "several_capsules")
        elif (
            tries[receipt.capsule_run_id] > 1
            or receipt.capsule_run_id in loaded.shared_capsules
        ):
            row = Row(number, CONFLICT, "capsule_claimed_twice")
        else:
            row = _join_try(receipt, capsule_root, claims)
        if row.state == JOINED and (loaded.rejected or claims.rejected):
            row = Row(number, UNKNOWN, "unreadable_receipt")
        if loop is not None:
            row = replace(row, iteration=loop.iteration, trajectory=loop.trajectory)
        elif iteration is not None:
            row = replace(row, iteration=iteration)
        rows.append(row)
    return rows


def _join_try(receipt: receipts.Receipt, capsule_root: str, claims: _Claims) -> Row:
    number = receipt.try_number
    on_disk = receipts.check_receipt(receipt, capsule_root)
    if on_disk == receipts.MISMATCH:
        return Row(number, CONFLICT, "capsule_changed")
    if on_disk != receipts.VERIFIED:
        return Row(number, UNKNOWN, "capsule_unavailable")

    mine = claims.by_capsule.get(receipt.capsule_run_id)
    if not mine:
        return Row(number, UNKNOWN, "no_mlflow_receipt")
    if any(c.capsule_digest != receipt.capsule_digest for c in mine):
        return Row(number, CONFLICT, "digest_differs")
    if any(c.status == "conflict" for c in mine):
        return Row(number, CONFLICT, "mlflow_conflict")
    # A run named without confirmation still makes the answer ambiguous.
    named = {c.mlflow_run_id for c in mine if c.mlflow_run_id is not None}
    if len(named) > 1 or any((c.matching_runs or 0) > 1 for c in mine):
        return Row(number, CONFLICT, "several_mlflow_runs")
    confirmed = {c.mlflow_run_id for c in mine if c.confirmed}
    if not confirmed:
        return Row(number, UNKNOWN, "mlflow_not_confirmed")
    (mlflow_run_id,) = confirmed
    assert mlflow_run_id is not None  # _claim refuses a confirmed status without one
    if claims.capsules_of[mlflow_run_id] != {receipt.capsule_run_id}:
        return Row(number, CONFLICT, "mlflow_run_shared")
    return Row(
        number, JOINED, None, receipt.capsule_run_id, mlflow_run_id, receipt.capsule_digest
    )
