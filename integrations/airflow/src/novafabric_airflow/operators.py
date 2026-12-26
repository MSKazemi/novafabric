"""``NovaCaptureOperator`` and ``NovaVerifyOperator`` (experimental).

Uses only the public Task SDK: ``BaseOperator`` and the task instance in the
context. Importing this module requires Airflow; :mod:`novafabric_airflow.versions`
says which version, and refuses an older one.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from airflow.sdk import BaseOperator  # type: ignore[import-not-found,unused-ignore]

from novafabric_airflow import archive, evidence, receipts, versions

versions.check()

XCOM_KEY = "nova_evidence"


class WorkloadFailedError(RuntimeError):
    """The captured command exited non-zero."""


class EvidenceGateError(RuntimeError):
    """The capsule did not pass the check."""


def _argv(value: object, name: str) -> list[str]:
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise TypeError(f"{name} must be a list of strings, not a shell string")
    if not all(isinstance(item, str) for item in value):
        raise TypeError(f"{name} must contain only strings")
    return list(value)


def _deployment(value: str | None) -> str | None:
    if value is not None and not (
        isinstance(value, str) and 0 < len(value) <= receipts.MAX_ID_CHARS
    ):
        raise ValueError("deployment must be None or 1 to 250 characters")
    return value


def _file_systems(value: object) -> tuple[str, ...] | None:
    if value is None:
        return None
    types = tuple(_argv(value, "archive_file_systems"))
    # An empty list is a lost setting: nothing could ever be ARCHIVED.
    if not types or not all(types):
        raise ValueError("archive_file_systems must be None or name file system types")
    return types


class NovaCaptureOperator(BaseOperator):  # type: ignore[misc,unused-ignore]
    """Run a command under ``nova capture``; the task fails if the command fails.

    *command* is never templated, so a DAG run's parameters cannot choose the
    program. *arguments* are templated and appended, each as one argv element.
    Capture problems do not fail the task; add :class:`NovaVerifyOperator` for that.
    With *receipt_root*, a detached correlation receipt is written for the capsule;
    a failure to write it does not fail the task.
    *deployment* names this Airflow deployment in the evidence. Give the check the
    same name. Nothing verifies it.
    With *archive_file_systems*, such as ``["nfs4"]``, a capsule is ``ARCHIVED`` only
    on a file system of one of these types; it changes nothing else.
    *durable_capsule_root* says that the storage under *capsule_root* outlives the
    worker. Without it the capsule is never called ``ARCHIVED``.

    A killed or timed-out task ends the command, and its capsule is still recorded.
    """

    template_fields: Sequence[str] = ("arguments",)
    _stopper: evidence.Stopper | None = None

    def __init__(
        self,
        *,
        command: Sequence[str],
        capsule_root: str,
        arguments: Sequence[str] = (),
        nova_executable: str | None = None,
        receipt_root: str | None = None,
        deployment: str | None = None,
        archive_file_systems: Sequence[str] | None = None,
        durable_capsule_root: bool = False,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self.command = _argv(command, "command")
        if not self.command:
            raise ValueError("command must not be empty")
        self.arguments = arguments
        self.capsule_root = capsule_root
        self.nova_executable = nova_executable
        self.receipt_root = receipt_root
        self.deployment = _deployment(deployment)
        self.archive_file_systems = _file_systems(archive_file_systems)
        self.durable_capsule_root = durable_capsule_root

    def execute(self, context: Any) -> dict[str, object]:
        ti = context["ti"]
        position = evidence.loop_of(ti)
        attempt = evidence.Attempt(
            ti.dag_id, ti.run_id, ti.task_id, ti.map_index, ti.try_number,
            self.deployment, None if isinstance(position, str) else position,
        )
        stopper = self._stopper = evidence.Stopper()
        outcome = evidence.capture(
            [*self.command, *_argv(self.arguments, "arguments")],
            self.capsule_root,
            attempt,
            nova=self.nova_executable,
            stopper=stopper,
        )
        if self.receipt_root and outcome.capsule_dir:
            receipts.record(
                attempt, outcome.capsule_dir, self.capsule_root, self.receipt_root
            )
        state, digest = archive.UNKNOWN, None
        # A negative status means a signal ended `nova` itself, possibly mid-write.
        if outcome.capsule_dir and outcome.exit_code >= 0:
            state, digest = archive.persist(
                outcome.capsule_dir,
                self.capsule_root,
                self.archive_file_systems,
                durable_root=self.durable_capsule_root,
            )
        reference = {
            **outcome.reference(attempt),
            "archive": state,
            "capsule_digest": digest,
        }
        if isinstance(position, str):
            reference["loop"] = position  # so that no check takes it for "outside a loop"
        # Pushed before raising, so a failed command still leaves its reference.
        ti.xcom_push(key=XCOM_KEY, value=reference)
        if stopper.interruption is not None:
            raise stopper.interruption
        if outcome.exit_code != 0:
            raise WorkloadFailedError(f"command exited with status {outcome.exit_code}")
        return reference

    def on_kill(self) -> None:
        """Airflow's hook for a killed or timed-out task."""
        if self._stopper is not None:
            self._stopper.stop()


class NovaVerifyOperator(BaseOperator):  # type: ignore[misc,unused-ignore]
    """Fail unless the capsule from *capture_task_id* is ``VALID``.

    The result also says whether the capsule is ``ARCHIVED`` or ``UNKNOWN``; with
    *require_archived*, ``UNKNOWN`` fails the task too.

    A mapped check looks up the same map index of the capture task. In a task loop, the
    check must be in the loop too: it accepts only a capsule of its own iteration. Set
    ``trigger_rule="all_done"`` to also check the capsule of a failed command,
    and then make later tasks depend on the capture task as well.
    """

    def __init__(
        self,
        *,
        capture_task_id: str,
        capsule_root: str,
        require_seal: bool = False,
        ca_bundle: str | None = None,
        nova_executable: str | None = None,
        require_archived: bool = False,
        deployment: str | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        if ca_bundle == "":
            raise ValueError("ca_bundle is empty; pass None to accept any signer")
        if ca_bundle and not require_seal:
            raise ValueError("ca_bundle has no effect without require_seal=True")
        self.capture_task_id = capture_task_id
        self.capsule_root = capsule_root
        self.require_seal = require_seal
        self.ca_bundle = ca_bundle
        self.nova_executable = nova_executable
        self.require_archived = require_archived
        self.deployment = _deployment(deployment)

    def execute(self, context: Any) -> dict[str, object]:
        ti = context["ti"]
        reference = ti.xcom_pull(
            task_ids=self.capture_task_id, key=XCOM_KEY, map_indexes=ti.map_index
        )
        state = evidence.check(
            reference,
            self.capsule_root,
            dag_id=ti.dag_id,
            dag_run_id=ti.run_id,
            task_id=self.capture_task_id,
            map_index=ti.map_index,
            deployment=self.deployment,
            loop=evidence.loop_of(ti),
            nova=self.nova_executable,
            require_seal=self.require_seal,
            ca_bundle=self.ca_bundle,
        )
        if state != evidence.VALID:
            raise EvidenceGateError(f"evidence gate: {state}")
        archived = archive.confirm(reference, self.capsule_root)
        if self.require_archived and archived != archive.ARCHIVED:
            raise EvidenceGateError(f"evidence gate: archive {archived}")
        return {
            "state": state,
            "archive": archived,
            "capsule_dir": reference["capsule_dir"],
            "seal_checked": self.require_seal,
        }
