"""Whether a finished DAG run left every capsule it was expected to leave.

No Airflow import and no NovaFabric import. The caller supplies what the
scheduler reported and what was expected; capsules are only read.

The answer is ``PASS``, ``FAIL`` or ``UNKNOWN``, and only ``PASS`` lets a
downstream step go on. ``PASS`` is about evidence, not success: a failed task
with its capsule is complete evidence.

What it rests on: the expected set is the caller's; the task states are the
scheduler's; receipts are unsigned. A signer is trusted only with *ca_bundle*.
Only its receipt and its directory under the capsule root tie a capsule to a
try; neither is signed.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass
from pathlib import Path

from novafabric_airflow import evidence, receipts

PASS = "PASS"
FAIL = "FAIL"
UNKNOWN = "UNKNOWN"

#: Reasons that mean "it cannot be told". Every other reason is a failure.
_UNKNOWN_REASONS = frozenset({
    "scheduler_unavailable", "receipt_store_unavailable", "unreadable_receipt",
    "check_unavailable", "not_finished", "try_number_out_of_range", "deployment_unknown",
    "may_have_reattached", "tries_out_of_order",
})
#: A task instance asks for one capsule per try; this bounds that work.
_MAX_TRIES = 1000
#: How many unreadable receipts a finding names.
_MAX_NAMED = 3

_Instance = tuple[str, int]


class EvidenceIncompleteError(RuntimeError):
    """The gate was asked to block, and the report is not ``PASS``."""


@dataclass(frozen=True)
class Policy:
    """What the DAG author expects, stated before looking at the evidence."""

    expected: frozenset[_Instance]
    """``(task_id, map_index)``; ``map_index`` is -1 for an unmapped task."""
    may_skip: frozenset[str] = frozenset()
    """Task ids that may end ``skipped`` without a capsule."""
    not_captured: frozenset[str] = frozenset()
    """Task ids that write no capsule, such as the gate itself."""
    may_reattach: frozenset[str] = frozenset()
    """Task ids whose retry may reconnect to the job an earlier try started, such as a
    pod, so that one capsule can cover several tries. Never makes a run ``PASS``."""
    require_seal: bool = True
    ca_bundle: str | None = None
    """Which signer is accepted; without it any signer passes."""

    def __post_init__(self) -> None:
        if not self.expected:
            raise ValueError("an empty expected set would pass any run")
        if self.not_captured & {task for task, _ in self.expected}:
            raise ValueError("a task cannot be both expected and not captured")
        if self.ca_bundle and not self.require_seal:
            raise ValueError("ca_bundle has no effect without require_seal")


@dataclass(frozen=True)
class TaskState:
    """One task instance as the scheduler reports it, at its latest try."""

    task_id: str
    map_index: int
    try_number: int
    state: str | None


@dataclass(frozen=True)
class Finding:
    """One reason the run is not ``PASS``. Run-wide reasons have no task."""

    reason: str
    task_id: str | None = None
    map_index: int | None = None
    try_number: int | None = None
    detail: str | None = None
    """For a person: what to look at. Only ``unreadable_receipt`` has one."""


@dataclass(frozen=True)
class Reference:
    """A capsule that passed: identifiers and the digest, never its content."""

    task_id: str
    map_index: int
    try_number: int
    capsule_run_id: str
    capsule_digest: str


@dataclass(frozen=True)
class Report:
    dag_id: str
    dag_run_id: str
    verdict: str
    findings: tuple[Finding, ...]
    evidence: tuple[Reference, ...]
    seal_checked: bool
    signer_pinned: bool
    deployment: str | None = None
    """As the caller named it; None means that it is not known."""
    may_skip: tuple[str, ...] = ()
    not_captured: tuple[str, ...] = ()
    """The policy's two exceptions, sorted, so that a reader of a ``PASS`` sees them."""
    may_reattach: tuple[str, ...] = ()
    """The tasks for which a try without a capsule can be ``may_have_reattached``."""

    def to_dict(self) -> dict[str, object]:
        """Fit for XCom or a task log."""
        return asdict(self)


def task_states(
    pages: Iterable[Mapping[str, object]], *, dag_id: str, dag_run_id: str
) -> tuple[TaskState, ...] | None:
    """``observed`` for :func:`evaluate`, from Airflow's REST API. No request is made here.

    *pages* are the decoded answers of
    ``GET /api/v2/dags/{dag_id}/dagRuns/{dag_run_id}/taskInstances``, read with
    ``limit`` and ``offset`` until all are there. ``None``, which :func:`evaluate`
    reports as ``UNKNOWN``, if an answer is malformed, is about another run, or the
    pages hold another number of task instances than ``total_entries`` says.
    """
    states: list[TaskState] = []
    seen: set[object] = set()
    totals: set[object] = set()
    try:
        for page in pages:
            totals.add(page["total_entries"])
            instances = page["task_instances"]
            if not isinstance(instances, list):
                return None
            for item in instances:
                if item["dag_id"] != dag_id or item["dag_run_id"] != dag_run_id:
                    return None
                task_id, state = item["task_id"], item["state"]
                map_index, try_number = item["map_index"], item["try_number"]
                if (type(task_id), type(map_index), type(try_number)) != (str, int, int):
                    return None
                if state is not None and not isinstance(state, str):
                    return None
                seen.add(item["id"])
                states.append(TaskState(task_id, map_index, try_number, state))
    except (KeyError, TypeError):
        return None
    # Offsets shift when rows change between requests: one is then read twice and another
    # not at all, with the right number of rows.
    if totals != {len(states)} or len(seen) != len(states):
        return None
    return tuple(states)


def require_pass(report: Report) -> None:
    """The downstream gate. Raises unless the verdict is ``PASS``."""
    if report.verdict != PASS:
        reasons = ", ".join(sorted({f.reason for f in report.findings}))
        details = "".join(f"; {f.detail}" for f in report.findings if f.detail)
        raise EvidenceIncompleteError(f"evidence gate: {report.verdict}: {reasons}{details}")


def evaluate(
    policy: Policy,
    observed: Iterable[TaskState] | None,
    capsule_root: str,
    receipt_root: str,
    *,
    dag_id: str,
    dag_run_id: str,
    deployment: str | None = None,
    nova: str | None = None,
) -> Report:
    """Compare the expected set, the scheduler's view and the capsules on disk.

    Pass ``observed=None`` when the scheduler cannot be asked; the verdict is
    then ``UNKNOWN``. Every try up to the reported one needs exactly one capsule.
    With *deployment*, only receipts that name it count. A receipt of this run is
    ``deployment_unknown`` if only one of it and the caller names a deployment.

    A try without a capsule is ``missing_capsule``. For a task in
    ``policy.may_reattach`` it is ``may_have_reattached`` if another try of the same
    instance has a capsule that passed: nothing here tells a job that outlived its
    try from a capsule that was lost.

    ``tries_out_of_order`` means that a later try's capsule did not start later than an
    earlier one's: they were exchanged, or a worker's clock is wrong.
    """
    findings: list[Finding] = []
    passed: list[Reference] = []

    def report() -> Report:
        reasons = {f.reason for f in findings}
        verdict = FAIL if reasons - _UNKNOWN_REASONS else UNKNOWN if reasons else PASS
        return Report(
            dag_id, dag_run_id, verdict, tuple(findings), tuple(passed),
            policy.require_seal, bool(policy.ca_bundle), deployment,
            tuple(sorted(policy.may_skip)), tuple(sorted(policy.not_captured)),
            tuple(sorted(policy.may_reattach)),
        )

    if observed is None:
        findings.append(Finding("scheduler_unavailable"))
        return report()
    try:
        found, unclear, rejected = receipts.scan_run(
            receipt_root, dag_id=dag_id, dag_run_id=dag_run_id, deployment=deployment
        )
    except OSError:
        findings.append(Finding("receipt_store_unavailable"))
        return report()
    if rejected:
        # It could be the receipt of a child nobody expected.
        findings.append(Finding("unreadable_receipt", detail=_unreadable(rejected)))

    unclear_tries = {(r.task_id, r.map_index, r.try_number) for r in unclear}
    for unclear_try in sorted(unclear_tries):
        findings.append(Finding("deployment_unknown", *unclear_try))

    states: dict[_Instance, TaskState] = {}
    for state in observed:
        key = (state.task_id, state.map_index)
        if key in states:
            findings.append(Finding("reported_twice", *key))
        states[key] = state

    claims: dict[_Instance, dict[int, list[receipts.Receipt]]] = {}
    for receipt in found:
        key = (receipt.task_id, receipt.map_index)
        claims.setdefault(key, {}).setdefault(receipt.try_number, []).append(receipt)
    run_ids = Counter(r.capsule_run_id for r in found)
    digests = Counter(r.capsule_digest for r in found)

    ignored = {key for key in states if key[0] in policy.not_captured}
    for key in sorted((states.keys() - ignored | claims.keys()) - policy.expected):
        findings.append(Finding("unexpected_instance", *key))

    for key in sorted(policy.expected):
        current = states.get(key)
        if current is None:
            findings.append(Finding("not_reported", *key))
            continue
        tries = claims.get(key, {})
        required: range = range(0)
        if current.try_number > _MAX_TRIES:
            findings.append(Finding("try_number_out_of_range", *key))
            continue
        if current.state in ("success", "failed"):
            if current.try_number < 1:
                # Marked by hand: nothing ran.
                findings.append(Finding("no_attempt", *key))
            required = range(1, current.try_number + 1)
        elif current.state == "skipped":
            if key[0] not in policy.may_skip:
                findings.append(Finding("skipped_not_allowed", *key))
            # A skip excuses only the last try: earlier ones ran before the retry.
            required = range(1, current.try_number)
        elif current.state == "removed":
            findings.append(Finding("removed", *key))
        elif current.state == "upstream_failed":
            findings.append(Finding("never_ran", *key))
        else:
            findings.append(Finding("not_finished", *key))
        reasons: dict[int, str | None] = {}
        good: list[receipts.Receipt] = []
        for number in sorted(tries.keys() | set(required)):
            if (*key, number) in unclear_tries:
                continue  # its capsule, or a second one: it cannot be told
            candidates = tries.get(number, [])
            reason: str | None
            if number > current.try_number:
                reason = "unexpected_try"
            elif not candidates:
                reason = "missing_capsule"
            elif len(candidates) > 1:
                reason = "conflicting_capsules"
            elif (run_ids[candidates[0].capsule_run_id] > 1
                  or digests[candidates[0].capsule_digest] > 1):
                reason = "shared_capsule"
            else:
                reason = _check(candidates[0], capsule_root, policy, nova)
            reasons[number] = reason
            if reason is None:
                receipt = candidates[0]
                good.append(receipt)
                passed.append(Reference(
                    *key, number, receipt.capsule_run_id, receipt.capsule_digest
                ))
        if not receipts.tries_in_order(good, capsule_root):
            findings.append(Finding("tries_out_of_order", *key))
        reattachable = key[0] in policy.may_reattach and None in reasons.values()
        for number, reason in reasons.items():
            if reason == "missing_capsule" and reattachable:
                reason = "may_have_reattached"
            if reason:
                findings.append(Finding(reason, *key, number))
    return report()


def _unreadable(rejected: tuple[str, ...]) -> str:
    """Names the first files; ``ascii`` because anyone who can write the store chose them."""
    names = ", ".join(ascii(name) for name in rejected[:_MAX_NAMED])
    more = f" and {len(rejected) - _MAX_NAMED} more" if len(rejected) > _MAX_NAMED else ""
    return f"cannot read {names}{more}; may belong to another DAG run, deployment or owner"


def _check(
    receipt: receipts.Receipt, capsule_root: str, policy: Policy, nova: str | None
) -> str | None:
    """Why this capsule does not count, or None."""
    state = receipts.check_receipt(receipt, capsule_root)
    if state != receipts.VERIFIED:
        return "capsule_changed" if state == receipts.MISMATCH else "capsule_unavailable"
    reference = {
        **receipt.attempt.identity(),
        "capsule_dir": str(Path(capsule_root).resolve() / receipt.capsule_path),
    }
    checked = evidence.check(
        reference,
        capsule_root,
        dag_id=receipt.dag_id,
        dag_run_id=receipt.dag_run_id,
        task_id=receipt.task_id,
        map_index=receipt.map_index,
        deployment=receipt.deployment,
        nova=nova,
        require_seal=policy.require_seal,
        ca_bundle=policy.ca_bundle,
    )
    if checked == evidence.VALID:
        return None
    return "check_unavailable" if checked == evidence.UNAVAILABLE else "capsule_invalid"
