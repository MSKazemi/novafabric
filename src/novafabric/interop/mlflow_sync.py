# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Delayed, explicit publish of a finished capsule's identifiers to MLflow (experimental).

A job with no network captures as usual. Later, on a host that can reach MLflow,
:func:`publish_run` creates one MLflow run per capsule carrying the tags built by
``_tags`` and nothing else: identifiers and the capsule digest. No prompts,
responses, environment, command, paths, host names, metrics or job outcome are
sent, and the capsule is only read.

The run is found again by its capsule run id tag, so publishing twice creates one
run. MLflow has no unique constraint, so a write also holds an exclusive ``flock`` on
``.<capsule run id>.mlflow-publish.lock`` beside the capsule directory, from the
lookup to the last check. A second publisher does not wait: it gets
``publish_in_progress``. The lock reaches only publishers that open that same file
on a filesystem that enforces ``flock`` between them; a platform without ``fcntl``
(Windows) publishes without a lock. See docs/integrations/mlflow.md.

As in :mod:`novafabric.interop.mlflow_link`, ``MLFLOW_TRACKING_URI`` is not
consulted and ``mlflow`` is an optional import.
"""

from __future__ import annotations

import logging
import os
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Final, Literal, Protocol

from pydantic import BaseModel, ConfigDict

from novafabric.interop.mlflow_link import (
    _ID_RE,
    TAG_CAPSULE_DIGEST,
    TAG_CAPSULE_RUN_ID,
    MlflowLinkError,
    _capsule_identity,
    _default_client,
    _describe_source,
    _exclusive_lock,
)

_log = logging.getLogger(__name__)

SCHEMA_VERSION: Literal["0.1.0"] = "0.1.0"
#: Set only on runs this module creates, so it never ends a run it did not start.
TAG_SYNC_RECORD_ID = "novafabric.sync.record_id"

#: Manifest statuses of a capsule that will not change any more.
_FINAL_STATUSES = frozenset(
    {"success", "failure", "partial", "aborted", "COMPLETE", "PARTIALLY_COMPLETE", "FAILED"}
)
_SLURM_ID_KEYS = ("job_id", "array_job_id", "array_task_id")
#: ``mlflow.entities.ViewType.ALL``: a deleted run must still be found.
_VIEW_ALL = 3
#: MLflow's status for the record itself; the job outcome stays in the capsule.
_RECORD_STATUS = "FINISHED"
#: MLflow settings, read by MLflow at each call, that hold while a run is written.
_QUIET: Final = {
    # Ending a run prints its address, with the login when the tracking URI holds one.
    "MLFLOW_SUPPRESS_PRINTING_URL_TO_STDOUT": "true",
    # Creating a run reports usage to the MLflow project's own server.
    "MLFLOW_DISABLE_TELEMETRY": "true",
}
#: Set to "false" while a caller must hear from the address it named, or not at all.
_REDIRECTS: Final = "MLFLOW_ALLOW_HTTP_REDIRECTS"
_quiet_lock = threading.Lock()
_quiet_before: list[dict[str, str | None]] = []

PublishStatus = Literal[
    "local_only",
    "dry_run",
    "published",
    "already_published",
    "conflict",
    "run_deleted",
    "run_unavailable",
    "publish_in_progress",
    "lock_unavailable",
    "write_failed",
    "terminate_failed",
    "readback_failed",
    "readback_mismatch",
]


class SyncClient(Protocol):
    """The ``mlflow.tracking.MlflowClient`` methods used here."""

    def search_runs(
        self,
        experiment_ids: list[str],
        filter_string: str = ...,
        run_view_type: int = ...,
        max_results: int = ...,
    ) -> Any: ...

    def create_run(
        self,
        experiment_id: str,
        start_time: int | None = ...,
        tags: dict[str, Any] | None = ...,
        run_name: str | None = ...,
    ) -> Any: ...

    def get_run(self, run_id: str) -> Any: ...

    def set_terminated(self, run_id: str, status: str | None = ...) -> Any: ...


class MlflowPublishReceipt(BaseModel):
    """The local record of one publish attempt."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal["0.1.0"] = SCHEMA_VERSION
    status: PublishStatus
    experiment_id: str
    mlflow_run_id: str | None = None
    #: How many active runs of the experiment had this capsule's tags, if one was found
    #: (at most 100 are read). With more than one, ``mlflow_run_id`` is only one of them.
    matching_runs: int | None = None
    mlflow_source: str | None = None
    capsule_run_id: str
    capsule_digest: str
    seal_status: Literal["absent", "valid"]
    #: Every tag this capsule publishes; on ``local_only``/``dry_run``, a preview.
    tags: dict[str, str]
    created_at: str


def _tags(run_id: str, digest: str, manifest: dict[str, Any]) -> dict[str, str]:
    """The allowlist. A manifest value that is not shaped like an identifier is left out."""
    tags = {
        TAG_SYNC_RECORD_ID: run_id,
        TAG_CAPSULE_RUN_ID: run_id,
        TAG_CAPSULE_DIGEST: digest,
    }
    for key in ("global_run_id", "parent_run_id"):
        value = manifest.get(key)
        if isinstance(value, str) and _ID_RE.fullmatch(value):
            tags[f"novafabric.capsule.{key}"] = value
    rank = manifest.get("rank")
    if isinstance(rank, int) and not isinstance(rank, bool) and 0 <= rank < 10**9:
        tags["novafabric.capsule.rank"] = str(rank)
    host = manifest.get("host")
    slurm = host.get("slurm") if isinstance(host, dict) else None
    if isinstance(slurm, dict):
        for key in _SLURM_ID_KEYS:
            value = slurm.get(key)
            if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 20:
                tags[f"novafabric.slurm.{key}"] = value
        # Tells the attempts of a requeued job apart; they share the job id.
        restarts = slurm.get("restart_count")
        if type(restarts) is int and 0 <= restarts < 10**9:
            tags["novafabric.slurm.restart_count"] = str(restarts)
    return tags


def _log_failure(event: str, exc: Exception) -> None:
    # The type only: the exception text can hold the tracking URI with its credentials.
    _log.warning(event, extra={"error_type": type(exc).__name__})


@contextmanager
def _quiet_mlflow(*, redirects: bool = True) -> Iterator[None]:
    """Hold :data:`_QUIET` for one call and put the caller's settings back.

    With ``redirects=False`` MLflow also follows no redirect, to any address.

    MLflow takes these from the environment only, so the whole process has them
    meanwhile. Of calls that overlap in threads, the first saves and the last restores.
    """
    with _quiet_lock:
        _quiet_before.append({key: os.environ.get(key) for key in (*_QUIET, _REDIRECTS)})
        os.environ.update(_QUIET if redirects else {**_QUIET, _REDIRECTS: "false"})
    try:
        yield
    finally:
        with _quiet_lock:
            if len(_quiet_before) > 1:
                _quiet_before.pop()
            else:
                for key, value in _quiet_before.pop().items():
                    if value is None:
                        os.environ.pop(key, None)
                    else:
                        os.environ[key] = value


def _end_record(client: SyncClient, run_id: str) -> bool:
    try:
        with _quiet_mlflow():
            client.set_terminated(run_id, _RECORD_STATUS)
    except Exception as exc:  # noqa: BLE001 — third-party client
        _log_failure("mlflow_set_terminated_failed", exc)
        return False
    return True


@contextmanager
def _publish_lock(capsule_dir: Path, capsule_run_id: str) -> Iterator[PublishStatus | None]:
    """Yield ``None`` while this caller may write, else the status that says why not.

    The file is beside the capsule, so the capsule is not changed.
    """
    # capsule_run_id matched _ID_RE, so it is a plain file name part.
    path = capsule_dir.resolve().parent / f".{capsule_run_id}.mlflow-publish.lock"
    with _exclusive_lock(path) as refused:
        if refused is None:
            yield None
        else:
            yield "publish_in_progress" if refused == "busy" else "lock_unavailable"


def publish_run(
    capsule_dir: str | Path,
    *,
    experiment_id: str,
    tracking_uri: str | None = None,
    client: SyncClient | None = None,
    dry_run: bool = True,
) -> MlflowPublishReceipt:
    """Publish the capsule at *capsule_dir* to *experiment_id*; see the module docstring.

    An existing run with the same capsule run id and another digest is a
    ``conflict``; a deleted one is not recreated. A remote failure is reported in
    ``status``, not raised, and publishing again is safe if the server keeps tags: a
    run that lost them is not found, so a second one is made. So check the run first
    after ``terminate_failed``, ``readback_failed`` or ``readback_mismatch``. Sealing
    a published capsule changes its digest, so seal first. Without the publish lock
    (see the module docstring) nothing is looked up or written; a dry run takes none.

    Raises:
        MlflowLinkError: bad experiment id, unusable or unfinished capsule,
            invalid seal, ``mlflow`` not installed, or ``dry_run=False`` with no
            destination.
    """
    if not _ID_RE.fullmatch(experiment_id):
        raise MlflowLinkError(f"not an MLflow experiment id: {experiment_id[:64]!r}")
    capsule_run_id, digest, seal, manifest = _capsule_identity(Path(capsule_dir))
    if manifest.get("status") not in _FINAL_STATUSES:
        raise MlflowLinkError("the capsule run is not finished; publish it once it is")
    tags = _tags(capsule_run_id, digest, manifest)
    if client is None and tracking_uri is not None:
        client = _default_client(tracking_uri)  # type: ignore[assignment]
    if client is None and not dry_run:
        raise MlflowLinkError("dry_run=False needs a client or a tracking_uri")

    def receipt(
        status: PublishStatus,
        mlflow_run_id: str | None = None,
        matching_runs: int | None = None,
    ) -> MlflowPublishReceipt:
        return MlflowPublishReceipt(
            status=status,
            experiment_id=experiment_id,
            mlflow_run_id=mlflow_run_id,
            matching_runs=matching_runs,
            mlflow_source=_describe_source(tracking_uri),
            capsule_run_id=capsule_run_id,
            capsule_digest=digest,
            seal_status=seal,
            tags=tags,
            created_at=datetime.now(timezone.utc).isoformat(),
        )

    if client is None:
        return receipt("local_only")

    def publish() -> MlflowPublishReceipt:
        return _publish_to(client, experiment_id, capsule_run_id, tags, dry_run, receipt)

    if dry_run:
        return publish()
    with _publish_lock(Path(capsule_dir), capsule_run_id) as refused:
        return receipt(refused) if refused else publish()


def _publish_to(
    client: SyncClient,
    experiment_id: str,
    capsule_run_id: str,
    tags: dict[str, str],
    dry_run: bool,
    receipt: Callable[..., MlflowPublishReceipt],
) -> MlflowPublishReceipt:
    """Look the run up and, unless *dry_run*, create or finish it."""
    digest = tags[TAG_CAPSULE_DIGEST]
    try:
        # capsule_run_id matched _ID_RE, so it cannot break out of the quotes.
        found = list(
            client.search_runs(
                [experiment_id],
                filter_string=f"tags.`{TAG_CAPSULE_RUN_ID}` = '{capsule_run_id}'",
                run_view_type=_VIEW_ALL,
                max_results=100,
            )
        )
        active = [run for run in found if str(run.info.lifecycle_stage) != "deleted"]
        if any(run.data.tags.get(TAG_CAPSULE_DIGEST) != digest for run in active):
            return receipt("conflict")
        if active:
            run_id = str(active[0].info.run_id)
            unfinished = str(active[0].info.status) == "RUNNING"
            ours = active[0].data.tags.get(TAG_SYNC_RECORD_ID) == capsule_run_id
    except Exception as exc:  # noqa: BLE001 — third-party client; never create unchecked
        _log_failure("mlflow_search_runs_failed", exc)
        return receipt("run_unavailable")
    if active:
        if unfinished and ours and not dry_run and not _end_record(client, run_id):
            return receipt("terminate_failed", run_id, len(active))
        return receipt("already_published", run_id, len(active))
    if found:
        return receipt("run_deleted")
    if dry_run:
        return receipt("dry_run")

    try:
        # Tags go in the create call, so a run is never left behind without them.
        with _quiet_mlflow():
            run = client.create_run(experiment_id, tags=dict(tags), run_name=capsule_run_id)
        run_id = str(run.info.run_id)
    except Exception as exc:  # noqa: BLE001 — may have succeeded; the next publish finds it
        _log_failure("mlflow_create_run_failed", exc)
        return receipt("write_failed")
    if not _end_record(client, run_id):
        return receipt("terminate_failed", run_id)
    try:
        written = dict(client.get_run(run_id).data.tags)
    except Exception as exc:  # noqa: BLE001 — third-party client
        _log_failure("mlflow_get_run_failed", exc)
        return receipt("readback_failed", run_id)
    if any(written.get(key) != value for key, value in tags.items()):
        return receipt("readback_mismatch", run_id)
    return receipt("published", run_id)
