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

import uuid
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from novafabric_airflow import evidence, receipts

PASS = "PASS"
FAIL = "FAIL"
UNKNOWN = "UNKNOWN"

#: Reasons that mean "it cannot be told". Every other reason is a failure.
_UNKNOWN_REASONS = frozenset({
    "scheduler_unavailable", "receipt_store_unavailable", "unreadable_receipt",
    "check_unavailable", "not_finished", "try_number_out_of_range", "deployment_unknown",
    "may_have_reattached", "tries_out_of_order", "loop_unknown", "loop_rerun",
    "iterations_out_of_order", "loop_region_unknown", "capsule_limit_reached",
})
#: A task instance asks for one capsule per try; this bounds that work.
_MAX_TRIES = 1000
#: Capsules that one call checks, each with up to two ``nova`` processes: room for several
#: tasks at Airflow's default limit of 1024 map indexes, with retries.
_MAX_CAPSULES = 10_000
#: In place of a reason: the limit was reached before this capsule. Never in a finding.
_NOT_CHECKED = "not checked"
#: How many unreadable receipts a finding names.
_MAX_NAMED = 3
#: How many findings, and how many references, ``Report.to_dict`` writes.
_MAX_WRITTEN = 500

_Instance = tuple[str, int]
#: Task id, map index and loop iteration; 0 for a task instance outside a loop.
_Pass = tuple[str, int, int]


class EvidenceIncompleteError(RuntimeError):
    """The gate was asked to block, and the report is not ``PASS``."""


@dataclass(frozen=True)
class Policy:
    """What the DAG author expects, stated before looking at the evidence."""

    expected: frozenset[_Instance]
    """``(task_id, map_index)``; ``map_index`` is -1 for an unmapped task. In a task loop
    it stands for every iteration that the scheduler reports, at least one."""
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
    iteration: int | None = None
    """Of a task loop, from 1; None outside a loop."""
    region_id: str | None = None
    """The UUID of Airflow's region that holds the task instance: for an unmapped task in a
    loop, the execution of the loop; for a mapped one, its expansion. None if not known."""


@dataclass(frozen=True)
class Finding:
    """One reason the run is not ``PASS``. Run-wide reasons have no task."""

    reason: str
    task_id: str | None = None
    map_index: int | None = None
    try_number: int | None = None
    detail: str | None = None
    """For a person: what to look at. ``unreadable_receipt`` and ``capsule_limit_reached``
    have one."""
    iteration: int | None = None
    """Of a task loop, from 1; None outside a loop, or if it is not known."""


@dataclass(frozen=True)
class Reference:
    """A capsule that passed: identifiers and the digest, never its content."""

    task_id: str
    map_index: int
    try_number: int
    capsule_run_id: str
    capsule_digest: str
    iteration: int | None = None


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
        """Fit for XCom or a task log: at most 500 findings, failures first, and 500 references.

        ``findings_omitted`` and ``evidence_omitted`` count the rest, which this object
        still has. The verdict is about all of them.
        """
        ordered = self.findings
        if len(ordered) > _MAX_WRITTEN:
            ordered = tuple(sorted(ordered, key=lambda f: f.reason in _UNKNOWN_REASONS))
        short = replace(
            self, findings=ordered[:_MAX_WRITTEN], evidence=self.evidence[:_MAX_WRITTEN]
        )
        return {
            **asdict(short),
            "findings_omitted": len(self.findings) - len(short.findings),
            "evidence_omitted": len(self.evidence) - len(short.evidence),
        }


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
                # Airflow before 3.4 has no such field.
                position = item.get("loop_iteration")
                iteration = None if position is None else position["iteration"]
                if iteration is not None and (type(iteration) is not int or iteration < 1):
                    return None
                if iteration is None and item.get("in_loop"):
                    return None
                region = item.get("region_id")  # left out where there is none
                if region is not None:
                    region = str(uuid.UUID(region))
                seen.add(item["id"])
                states.append(
                    TaskState(task_id, map_index, try_number, state, iteration, region)
                )
    except (KeyError, TypeError, AttributeError, ValueError):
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
    max_capsules: int = _MAX_CAPSULES,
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
    ``iterations_out_of_order`` says the same over all tries of all loop iterations.

    ``loop_unknown`` means that only one of a receipt and the scheduler places the task in
    a loop. A rerun of a loop replaces iterations. Only a receipt with the region that the
    scheduler reports for its iteration counts; ``loop_rerun`` means that there is one of
    another region or of a rerun, and is never a pass. ``loop_region_unknown`` means that
    the region cannot be compared: the state has none, or the task is mapped, for which
    Airflow reports the region of the expansion instead.

    At most *max_capsules* capsules are checked, because each one is hashed and costs up
    to two ``nova`` runs. If the run has more, ``capsule_limit_reached`` says how many
    were left, and the verdict is not ``PASS``. What needs no capsule to be opened, such
    as ``missing_capsule``, is still found for all of them.

    Raises:
        ValueError: *max_capsules* is less than 1.
    """
    if max_capsules < 1:
        raise ValueError("max_capsules must be at least 1")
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

    def find(reason: str, key: _Pass, number: int | None = None) -> None:
        findings.append(Finding(reason, *key[:2], number, iteration=key[2] or None))

    unclear_tries = {(_pass(r), r.try_number) for r in unclear}
    for unclear_key, number in sorted(unclear_tries):
        find("deployment_unknown", unclear_key, number)

    states: dict[_Pass, TaskState] = {}
    for state in observed:
        key = (state.task_id, state.map_index, state.iteration or 0)
        if key in states:
            find("reported_twice", key)
        states[key] = state
    reported: dict[_Instance, list[_Pass]] = {}
    for key in sorted(states):
        reported.setdefault(key[:2], []).append(key)

    regions = {
        key: state.region_id
        for key, state in states.items()
        if key[2] and key[1] < 0 and state.region_id is not None
    }

    # What a rerun of these left behind is covered by this one reason.
    rerun = {r.task_id for r in found if r.loop and r.loop.trajectory > 1}
    claims: dict[_Pass, dict[int, list[receipts.Receipt]]] = {}
    unplaced: set[tuple[str, int, int]] = set()
    for receipt in found:
        key = _pass(receipt)
        in_loop = {k[2] > 0 for k in reported.get(key[:2], [])}
        if in_loop and (key[2] > 0) not in in_loop:
            unplaced.add((*key[:2], receipt.try_number))
            find("loop_unknown", key, receipt.try_number)
            continue
        if receipt.loop and receipt.loop.region_id != regions.get(key, receipt.loop.region_id):
            rerun.add(key[0])
            continue  # of an execution of the loop that this iteration is not from
        claims.setdefault(key, {}).setdefault(receipt.try_number, []).append(receipt)
    for task in sorted(rerun):
        findings.append(Finding("loop_rerun", task))
    run_ids = Counter(r.capsule_run_id for r in found)
    digests = Counter(r.capsule_digest for r in found)

    ignored = {key for key in states if key[0] in policy.not_captured}
    expected: list[_Pass] = []
    for instance in sorted(policy.expected):
        if instance not in reported:
            findings.append(Finding("not_reported", *instance))
        expected += reported.get(instance, [])
    for key in sorted(states.keys() - ignored | claims.keys()):
        # An expected instance that nobody reports has its own reason, once.
        if key[:2] in policy.expected and (key in states or not key[2]):
            continue
        if key in states or key[0] not in rerun:
            find("unexpected_instance", key)

    by_instance: dict[_Instance, list[receipts.Receipt]] = {}
    checked = unchecked = 0
    for key in expected:
        current = states[key]
        if key[2] and key not in regions:
            find("loop_region_unknown", key)
        tries = claims.get(key, {})
        required: range = range(0)
        if current.try_number > _MAX_TRIES:
            find("try_number_out_of_range", key)
            continue
        if current.state in ("success", "failed"):
            if current.try_number < 1:
                # Marked by hand: nothing ran.
                find("no_attempt", key)
            required = range(1, current.try_number + 1)
        elif current.state == "skipped":
            if key[0] not in policy.may_skip:
                find("skipped_not_allowed", key)
            # A skip excuses only the last try: earlier ones ran before the retry.
            required = range(1, current.try_number)
        elif current.state == "removed":
            find("removed", key)
        elif current.state == "upstream_failed":
            find("never_ran", key)
        else:
            find("not_finished", key)
        reasons: dict[int, str | None] = {}
        good: list[receipts.Receipt] = []
        for number in sorted(tries.keys() | set(required)):
            if (key, number) in unclear_tries or (*key[:2], number) in unplaced:
                continue  # its capsule, or a second one: it cannot be told
            candidates = tries.get(number, [])
            reason: str | None
            if key[0] in rerun and (
                number > current.try_number
                or len({r.loop.trajectory for r in candidates if r.loop}) > 1
            ):
                continue
            if number > current.try_number:
                reason = "unexpected_try"
            elif not candidates:
                reason = "missing_capsule"
            elif len(candidates) > 1:
                reason = "conflicting_capsules"
            elif (run_ids[candidates[0].capsule_run_id] > 1
                  or digests[candidates[0].capsule_digest] > 1):
                reason = "shared_capsule"
            elif checked >= max_capsules:
                unchecked += 1
                reason = _NOT_CHECKED
            else:
                checked += 1
                reason = _check(candidates[0], capsule_root, policy, nova)
            reasons[number] = reason
            if reason is None:
                receipt = candidates[0]
                good.append(receipt)
                passed.append(Reference(
                    *key[:2], number, receipt.capsule_run_id, receipt.capsule_digest,
                    key[2] or None,
                ))
        if not receipts.tries_in_order(good, capsule_root):
            find("tries_out_of_order", key)
        by_instance.setdefault(key[:2], []).extend(good)
        # A capsule that was not checked could be the good one.
        reattachable = key[0] in policy.may_reattach and not {None, _NOT_CHECKED}.isdisjoint(
            reasons.values()
        )
        for number, reason in reasons.items():
            if reason == "missing_capsule" and reattachable:
                reason = "may_have_reattached"
            if reason and reason != _NOT_CHECKED:
                find(reason, key, number)
    if unchecked:
        findings.append(Finding(
            "capsule_limit_reached",
            detail=f"{unchecked} capsules not checked, max_capsules is {max_capsules}",
        ))
    for instance, mine in by_instance.items():
        if not receipts.iterations_in_order(mine, capsule_root):
            findings.append(Finding("iterations_out_of_order", *instance))
    return report()


def _pass(receipt: receipts.Receipt) -> _Pass:
    return receipt.task_id, receipt.map_index, receipt.loop.iteration if receipt.loop else 0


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
        loop=receipt.loop,
        nova=nova,
        require_seal=policy.require_seal,
        ca_bundle=policy.ca_bundle,
    )
    if checked == evidence.VALID:
        return None
    return "check_unavailable" if checked == evidence.UNAVAILABLE else "capsule_invalid"
