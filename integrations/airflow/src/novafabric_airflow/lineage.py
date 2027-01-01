"""Join the tries of one task instance to their capsules, for OpenLineage.

No Airflow import and no NovaFabric import.

The events are the ones ``nova lineage emit-openlineage`` writes for the
capsule, with one added run facet, ``novafabric_airflow``. Run id and job stay
the exporter's, so a consumer that already has the capsule's run gains a facet
and not a second run. Nothing is emitted for the Airflow task itself (that is
the Airflow OpenLineage provider's job), and nothing is sent anywhere: the
caller delivers the events.

The join rests on receipts, which are unsigned and self-reported.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
import uuid
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from novafabric_airflow import receipts

MATCHED = "MATCHED"
AMBIGUOUS = "AMBIGUOUS"
UNKNOWN = "UNKNOWN"

FACET_KEY = "novafabric_airflow"
_PRODUCER = "https://novafabric.ai/"
_PARENT_SCHEMA_URL = "https://openlineage.io/spec/facets/1-0-0/ParentRunFacet.json"
#: OpenLineage asks for one immutable address per version of a facet's schema. The version
#: is in the path, and a test holds the file unchanged: a changed facet needs a new one.
_SCHEMA_URL = (
    "https://raw.githubusercontent.com/MSKazemi/novafabric/main/integrations/airflow/schemas/"
    "0-1-0/NovaFabricAirflowRunFacet.json#/$defs/NovaFabricAirflowRunFacet"
)
_EXPORT_TIMEOUT_S = 120
_REDACTED = "[REDACTED]"
#: The exporter's note about lines it could not read: the events are then not all of them.
#: Only the file name is kept; the note also holds the capsule's path.
_UNREAD_RE = re.compile(
    r"^warning: .*: \d+ lines? of ([\w.-]+) could not be read and (?:is|are) not in ", re.M
)
#: A DAG run id is free text chosen by whoever triggers the run, and the facet leaves
#: this machine. Common shapes only; this is not NovaFabric's full secret scan.
_SECRET_LIKE = re.compile(
    r"(?:pass(?:word|wd)?|secret|token|api[_-]?key|authorization|credential)s?\s*[=:]"
    r"|bearer\s+\S"
    r"|://[^/\s:@]*:[^/\s@]+@"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY"
    r"|\beyJ[\w-]{8,}\.[\w-]{8,}\."
    r"|(?<![a-z0-9])(?:sk-|glpat-|xox[abeprs]-|AIza)(?=[\w-]*\d)[\w-]{16,}"
    r"|(?<![a-z0-9])(?:gh[pousr]_|github_pat_|hf_)[a-z0-9]{20,}"
    # A GitHub installation token may be the app id and a JSON Web Token, which the two
    # shapes above do not reach: "_" ends the first and stops the word boundary of the second.
    r"|(?<![a-z0-9])ghs_[0-9]+_eyJ[\w-]{8,}"
    r"|(?<![a-z0-9])lsv2_(?:pt|sk|tr)_[a-z0-9_]{20,}"
    r"|(?<![a-z0-9])(?:AKIA|ASIA)[A-Z0-9]{16}(?![a-z0-9])",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ParentRun:
    """The Airflow run as its own OpenLineage events name it. Not checked, only copied."""

    run_id: str
    """The ``runId`` of those events, a UUID. Not Airflow's ``dag_run_id``."""
    job_namespace: str
    job_name: str

    def __post_init__(self) -> None:
        try:
            canonical = str(uuid.UUID(self.run_id))
        except (ValueError, AttributeError, TypeError):
            canonical = None
        if canonical is None or canonical != self.run_id.lower():
            raise ValueError("the parent run id is not a UUID")
        if not self.job_namespace or not self.job_name:
            raise ValueError("the parent job needs a namespace and a name")


@dataclass(frozen=True)
class Row:
    """One try. The capsule fields are set, and events returned, only if ``MATCHED``.

    In a task loop a row is one try of one iteration.
    """

    try_number: int
    state: str
    capsule_run_id: str | None
    openlineage_run_id: str | None
    events: tuple[dict[str, Any], ...]
    parent_linked: bool = False
    """Whether the events name the *parent* given to :func:`correlate`."""
    reason: str | None = None
    """``unreadable_receipt`` if only that withheld a match; None for every other row."""
    iteration: int | None = None
    """The loop iteration, from 1. None outside a task loop, or if it is not known."""
    trajectory: int | None = None
    """1, and more after a rerun replaced iterations of the loop. None as ``iteration``."""
    unread_files: tuple[str, ...] = ()
    """Capsule files with lines that the exporter could not read, so ``events`` lack them."""


@dataclass(frozen=True)
class Correlation:
    rows: tuple[Row, ...]
    """Ordered by loop iteration, rerun and try number."""
    rejected: int
    """Receipt files anywhere in the store that could not be read as receipts."""


def correlate(
    receipt_root: str,
    capsule_root: str,
    *,
    dag_id: str,
    dag_run_id: str,
    task_id: str,
    map_index: int,
    deployment: str | None = None,
    parent: ParentRun | None = None,
    expected_tries: Iterable[int] = (),
    nova: str | None = None,
) -> Correlation:
    """One row for every try with a receipt, and for every one of *expected_tries*.

    A task in a loop has one row for each try of each iteration. An expected try number
    that no receipt of any iteration has gets one row without an iteration.

    ``AMBIGUOUS``: one try has several capsules (see :func:`receipts.conflicts`), or one
    capsule is claimed by several tries, of this task instance or of another one.
    ``UNKNOWN``: no receipt, the capsule cannot be read or no longer has the receipt's
    digest, or it was not exported. A receipt that never arrived is only visible in
    *expected_tries*. While the store holds a file that cannot be read as a receipt, no row
    is ``MATCHED``: it might be the contradicting one.

    With *deployment*, only receipts that name it are joined. A try with a receipt of
    an unknown deployment (see :func:`receipts.load`) is ``UNKNOWN``.

    *parent* becomes the ``ParentRunFacet`` of the events, unless the capsule already
    names another parent or *parent* is the capsule's own run.

    Raises:
        ValueError: *deployment* is empty.
        OSError: *receipt_root*, or a directory in it, cannot be listed.
    """
    loaded = receipts.load(
        receipt_root, dag_id=dag_id, dag_run_id=dag_run_id,
        task_id=task_id, map_index=map_index, deployment=deployment,
    )
    unclear = {receipts.position(r) for r in loaded.unknown_deployment}
    claims = Counter(r.capsule_run_id for r in loaded.receipts)
    by_position = {receipts.position(r): r for r in loaded.receipts}
    conflicting = receipts.conflicts(loaded.receipts)
    seen = {number for _, number in (*by_position, *unclear)}
    positions = {*by_position, *unclear, *((None, n) for n in expected_tries if n not in seen)}
    rows = []
    for where in sorted(positions, key=receipts.position_order):
        loop, number = where
        receipt = by_position.get(where)
        if receipt is None or where in unclear:
            row = Row(number, UNKNOWN, None, None, ())
        elif (
            where in conflicting
            or claims[receipt.capsule_run_id] > 1
            or receipt.capsule_run_id in loaded.shared_capsules
        ):
            row = Row(number, AMBIGUOUS, None, None, ())
        else:
            row = _join(receipt, capsule_root, parent, nova)
            if row.state == MATCHED and loaded.rejected:
                row = Row(number, UNKNOWN, None, None, (), reason="unreadable_receipt")
        if loop is not None:
            row = replace(row, iteration=loop.iteration, trajectory=loop.trajectory)
        rows.append(row)
    return Correlation(tuple(rows), loaded.rejected)


def _join(
    receipt: receipts.Receipt, capsule_root: str, parent: ParentRun | None, nova: str | None
) -> Row:
    unknown = Row(receipt.try_number, UNKNOWN, None, None, ())
    if receipts.check_receipt(receipt, capsule_root) != receipts.VERIFIED:
        return unknown
    events, unread = _export(Path(capsule_root).resolve() / receipt.capsule_path, nova)
    try:
        (run_id,) = {str(event["run"]["runId"]) for event in events}
        for event in events:
            event["run"].setdefault("facets", {})[FACET_KEY] = _facet(receipt)
        linked = parent is not None and _link(events, run_id, parent)
    except (KeyError, TypeError, ValueError, AttributeError):
        return unknown
    return Row(
        receipt.try_number, MATCHED, receipt.capsule_run_id, run_id, tuple(events),
        linked, unread_files=unread,
    )


def _link(events: list[Any], run_id: str, parent: ParentRun) -> bool:
    if parent.run_id.lower() == run_id.lower() or any(
        "parent" in event["run"]["facets"] for event in events
    ):
        return False
    for event in events:
        event["run"]["facets"]["parent"] = {
            "_producer": _PRODUCER,
            "_schemaURL": _PARENT_SCHEMA_URL,
            "run": {"runId": parent.run_id},
            "job": {
                "namespace": _public(parent.job_namespace), "name": _public(parent.job_name),
            },
        }
    return True


def _export(capsule: Path, nova: str | None) -> tuple[list[Any], tuple[str, ...]]:
    """The exporter's events for *capsule*, empty if it wrote none, and the capsule files
    with lines that it says it left out."""
    executable = shutil.which(nova or "nova")
    if executable is None:
        return [], ()
    try:
        with tempfile.TemporaryDirectory() as scratch:
            out = Path(scratch) / "events.ndjson"
            done = subprocess.run(
                [executable, "lineage", "emit-openlineage", str(capsule),
                 "--output", str(out)],
                capture_output=True, check=False, timeout=_EXPORT_TIMEOUT_S,
            )
            if done.returncode != 0:
                return [], ()
            text = out.read_text(encoding="utf-8")
        warned = done.stderr.decode("utf-8", errors="replace")
        unread = tuple(sorted(set(_UNREAD_RE.findall(warned))))
        return [json.loads(line) for line in text.split("\n") if line], unread
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return [], ()


def _public(identifier: str) -> str:
    """*identifier*, or a marker for the whole of it if part looks like a secret."""
    return _REDACTED if _SECRET_LIKE.search(identifier) else identifier


def _facet(receipt: receipts.Receipt) -> dict[str, object]:
    """Identifiers and the digest only: no command, argument, output or path."""
    # Left out when unknown, so that no consumer takes two unknown ones for equal.
    named = {} if receipt.deployment is None else {"deployment": _public(receipt.deployment)}
    return {
        "_producer": _PRODUCER,
        "_schemaURL": _SCHEMA_URL,
        **named,
        "dagId": _public(receipt.dag_id),
        "dagRunId": _public(receipt.dag_run_id),
        "taskId": _public(receipt.task_id),
        "mapIndex": receipt.map_index,
        "tryNumber": receipt.try_number,
        "capsuleDigest": receipt.capsule_digest,
        "identityTrust": receipt.identity_trust,
    }
