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
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from novafabric_airflow import receipts

JOINED = "JOINED"
UNKNOWN = "UNKNOWN"
CONFLICT = "CONFLICT"

#: The statuses under which the MLflow run was seen to carry the capsule's tags.
_CONFIRMED = frozenset({"published", "already_linked", "already_published"})
_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,128}")
_DIGEST_RE = re.compile(r"sha256:[0-9a-f]{64}")


@dataclass(frozen=True)
class Row:
    """One try. The identifiers are set only if ``JOINED``, the reason only if not."""

    try_number: int
    state: str
    reason: str | None = None
    capsule_run_id: str | None = None
    mlflow_run_id: str | None = None
    capsule_digest: str | None = None


@dataclass(frozen=True)
class Report:
    rows: tuple[Row, ...]
    """Ordered by try number."""
    rejected_airflow: int
    """Files anywhere in the receipt store that are not correlation receipts."""
    rejected_mlflow: int
    """Supplied values that are not MLflow link or publish receipts."""


@dataclass(frozen=True)
class _Claim:
    """The fields of an MLflow receipt that the join reads; the rest is ignored."""

    status: str
    capsule_run_id: str
    capsule_digest: str
    mlflow_run_id: str | None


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
    return _Claim(status, run_id, digest, mlflow_run_id)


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
    unclear = {r.try_number for r in loaded.unknown_deployment}
    parsed = [_claim(value) for value in mlflow_receipts]
    claims = [claim for claim in parsed if claim is not None]
    rejected = len(parsed) - len(claims)
    tries = Counter(r.capsule_run_id for r in loaded.receipts)
    by_try = {r.try_number: r for r in loaded.receipts}

    rows = []
    for number in sorted({*by_try, *unclear, *expected_tries}):
        receipt = by_try.get(number)
        if number in unclear:
            row = Row(number, UNKNOWN, "deployment_unknown")
        elif receipt is None:
            row = Row(number, UNKNOWN, "no_airflow_receipt")
        elif number in loaded.conflicting_tries:
            row = Row(number, CONFLICT, "several_capsules")
        elif (
            tries[receipt.capsule_run_id] > 1
            or receipt.capsule_run_id in loaded.shared_capsules
        ):
            row = Row(number, CONFLICT, "capsule_claimed_twice")
        else:
            row = _join_try(receipt, capsule_root, claims)
        if row.state == JOINED and (loaded.rejected or rejected):
            row = Row(number, UNKNOWN, "unreadable_receipt")
        rows.append(row)
    return Report(tuple(rows), loaded.rejected, rejected)


def _join_try(receipt: receipts.Receipt, capsule_root: str, claims: list[_Claim]) -> Row:
    number = receipt.try_number
    on_disk = receipts.check_receipt(receipt, capsule_root)
    if on_disk == receipts.MISMATCH:
        return Row(number, CONFLICT, "capsule_changed")
    if on_disk != receipts.VERIFIED:
        return Row(number, UNKNOWN, "capsule_unavailable")

    mine = [c for c in claims if c.capsule_run_id == receipt.capsule_run_id]
    if not mine:
        return Row(number, UNKNOWN, "no_mlflow_receipt")
    if any(c.capsule_digest != receipt.capsule_digest for c in mine):
        return Row(number, CONFLICT, "digest_differs")
    if any(c.status == "conflict" for c in mine):
        return Row(number, CONFLICT, "mlflow_conflict")
    # A run named without confirmation still makes the answer ambiguous.
    named = {c.mlflow_run_id for c in mine if c.mlflow_run_id is not None}
    if len(named) > 1:
        return Row(number, CONFLICT, "several_mlflow_runs")
    confirmed = {c.mlflow_run_id for c in mine if c.status in _CONFIRMED}
    if not confirmed:
        return Row(number, UNKNOWN, "mlflow_not_confirmed")
    (mlflow_run_id,) = confirmed
    if any(
        c.mlflow_run_id == mlflow_run_id
        and c.status in _CONFIRMED
        and c.capsule_run_id != receipt.capsule_run_id
        for c in claims
    ):
        return Row(number, CONFLICT, "mlflow_run_shared")
    return Row(
        number, JOINED, None, receipt.capsule_run_id, mlflow_run_id, receipt.capsule_digest
    )
