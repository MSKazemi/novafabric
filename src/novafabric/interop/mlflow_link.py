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

"""Opt-in back-link from an MLflow run to a local Run Capsule (experimental).

:func:`link_run` builds a local :class:`MlflowLinkReceipt` that names one capsule
digest and one MLflow run id. Without a client or a ``tracking_uri`` it does that
offline. With one it reads the run, and only with ``dry_run=False`` writes the two
allowlisted tags (the capsule digest and capsule run id) and reads them back.

Nothing else is ever sent: no capsule files, prompts, outputs, paths or seal
material. The capsule is only read. ``MLFLOW_TRACKING_URI`` is not consulted, so
a link goes remote only when the caller names the destination.

MLflow cannot set a tag only if it is absent, so a write holds an exclusive ``flock``
on ``.<MLflow run id>.mlflow-link.lock`` beside the capsule directory, from the read
to the read-back. A second link does not wait: it gets ``link_in_progress``. Where the
lock cannot be taken nothing is written: ``lock_unavailable``. A platform without
``fcntl`` (Windows) writes without a lock, so two links can race there.

An MLflow tag is a mutable claim anyone with write access can change. The local
receipt is the record; :func:`check_link` compares a tag against it and never
updates the receipt from a tag. The receipt is unsigned, so it is as trustworthy
as the place it is kept.

While a run is read or written, MLflow's HTTP client is told to follow no redirect and
to queue no write. :func:`link_run` raises :class:`MlflowLinkError` when MLflow reports a
3xx status; otherwise the failure is a status. A Databricks tracking URI is refused, and
so is a client whose ``tracking_uri`` is one. A client or a tracking store plugin that
sends requests by other means than MLflow's HTTP client is not covered.

``mlflow`` is an optional import, made only when a ``tracking_uri`` is given
without a client.
"""

from __future__ import annotations

import importlib
import logging
import os
import re
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Final, Literal, Protocol
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, ValidationError

from novafabric._capsule_fs import CapsuleEntryError
from novafabric._capsule_manifest import CapsuleManifestError, read_capsule_manifest
from novafabric.adapters.mlflow import _HTTP_STATUS_RE, names_missing_sqlite_file
from novafabric.capture.hooks._fail_open import exception_text
from novafabric.events.hygiene import redact_url
from novafabric.evidence.merkle import capsule_root

try:
    import fcntl
except ImportError:  # Windows: no flock, so a write is not locked
    fcntl = None  # type: ignore[assignment]

_log = logging.getLogger(__name__)

SCHEMA_VERSION: Literal["0.1.0"] = "0.1.0"
TAG_CAPSULE_DIGEST = "novafabric.capsule.digest"
TAG_CAPSULE_RUN_ID = "novafabric.capsule.run_id"
#: The only tag keys this module writes.
TAG_ALLOWLIST: tuple[str, ...] = (TAG_CAPSULE_DIGEST, TAG_CAPSULE_RUN_ID)

#: Annotation streams appended after sealing; they must not change the digest.
_ANNOTATION_FILES = frozenset({"scores.jsonl", "comments.jsonl"})
_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,128}")
_MAX_RECEIPT_BYTES = 64 * 1024
#: Store addresses that are named by their scheme; anything else may be part of a secret.
_STORE_SCHEMES = frozenset({"file", "sqlite", "postgresql", "mysql", "mssql", "uc"})
#: MLflow settings, read by MLflow at each call, that hold while a run is written.
_QUIET: Final = {
    # Ending a run prints its address, with the login when the tracking URI holds one.
    "MLFLOW_SUPPRESS_PRINTING_URL_TO_STDOUT": "true",
    # Creating a run reports usage to the MLflow project's own server.
    "MLFLOW_DISABLE_TELEMETRY": "true",
    # A queued write is sent after these settings are put back, so it could follow a redirect.
    "MLFLOW_ENABLE_ASYNC_LOGGING": "false",
}
#: Set to "false" while a caller must hear from the address it named, or not at all.
_REDIRECTS: Final = "MLFLOW_ALLOW_HTTP_REDIRECTS"
_quiet_lock = threading.Lock()
_quiet_before: list[dict[str, str | None]] = []

LinkStatus = Literal[
    "local_only",
    "dry_run",
    "published",
    "already_linked",
    "conflict",
    "run_unavailable",
    "run_deleted",
    "write_failed",
    "readback_failed",
    "readback_mismatch",
    "link_in_progress",
    "lock_unavailable",
]
TagState = Literal["matches", "differs", "missing", "unavailable", "not_checked"]


class MlflowLinkError(Exception):
    """A link cannot be built, saved or read."""


class TrackingClient(Protocol):
    """The two ``mlflow.tracking.MlflowClient`` methods used here."""

    def get_run(self, run_id: str) -> Any: ...

    def set_tag(self, run_id: str, key: str, value: Any) -> Any: ...


class MlflowLinkReceipt(BaseModel):
    """The local record of one link attempt."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal["0.1.0"] = SCHEMA_VERSION
    status: LinkStatus
    mlflow_run_id: str
    mlflow_source: str | None = None
    mlflow_run_status: str | None = None
    capsule_run_id: str
    capsule_digest: str
    seal_status: Literal["absent", "valid"]
    tags_written: tuple[str, ...] = ()
    created_at: str


class LinkCheck(BaseModel):
    """Result of comparing a receipt with the capsule and, optionally, the tags."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    capsule_matches: bool
    tag_state: TagState


def _capsule_identity(
    capsule_dir: Path,
) -> tuple[str, str, Literal["absent", "valid"], dict[str, Any]]:
    """``(capsule run id, digest, seal status, manifest)``; refuses a broken capsule."""
    from novafabric.compliance.export._seal_guard import seal_verdict  # noqa: PLC0415
    from novafabric.trust.novaseal.capsule_verify import seal_status_of  # noqa: PLC0415

    try:
        # Before the manifest, which a broken seal can make unreadable: this names the cause.
        verdict = seal_verdict(capsule_dir)
        seal = seal_status_of(verdict)
        if verdict.reason == "seal_config_unusable":
            raise MlflowLinkError(
                "the capsule seal could not be checked, the NovaSeal configuration failed: "
                f"{verdict.detail}; not linking it"
            )
        if seal == "invalid":
            raise MlflowLinkError("the capsule seal does not verify; not linking it")
        manifest = read_capsule_manifest(capsule_dir, operation="mlflow-link")
        if manifest is None:
            raise MlflowLinkError(f"{capsule_dir} is not a capsule: no manifest")
        digest = capsule_root(capsule_dir, exclude=lambda p: p.name in _ANNOTATION_FILES)
    except (OSError, CapsuleEntryError, CapsuleManifestError) as exc:
        raise MlflowLinkError(f"cannot read capsule {capsule_dir}: {exc}") from exc
    run_id = manifest.data.get("run_id")
    if not isinstance(run_id, str) or not _ID_RE.fullmatch(run_id):
        raise MlflowLinkError("the capsule run_id is missing or not a safe tag value")
    return run_id, digest, seal, manifest.data


def _describe_source(tracking_uri: str | None) -> str | None:
    """The tracking destination without credentials, query or local paths."""
    if tracking_uri is None:
        return None
    try:
        scheme = urlsplit(tracking_uri).scheme
    except ValueError:
        return "unknown"
    if scheme in ("http", "https"):
        return redact_url(tracking_uri)
    if tracking_uri.startswith("databricks"):
        return "databricks"
    if not scheme:
        return "local"
    scheme = scheme.partition("+")[0]  # postgresql+psycopg2
    return f"{scheme}:" if scheme in _STORE_SCHEMES else "unknown"


def _default_client(tracking_uri: str, **options: str) -> TrackingClient:
    if names_missing_sqlite_file(tracking_uri):
        raise MlflowLinkError("the SQLite file does not exist, and MLflow would create it")
    try:
        tracking = importlib.import_module("mlflow.tracking")
    except ImportError as exc:
        raise MlflowLinkError(
            "publishing needs the mlflow package: pip install mlflow"
        ) from exc
    try:
        client: TrackingClient = tracking.MlflowClient(tracking_uri=tracking_uri, **options)
    except Exception as exc:  # noqa: BLE001 — third-party client, e.g. an unsupported URI
        # ``from None``: the exception text can hold the tracking URI with its credentials.
        raise MlflowLinkError(
            f"cannot create the MLflow client: {type(exc).__name__}; check the tracking_uri"
        ) from None
    return client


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


def _refuse_redirect(exc: Exception, left_behind: str) -> None:
    """Raise when *exc* reports a redirect: publishing again would only meet it again."""
    answered = _HTTP_STATUS_RE.search(exception_text(exc))
    if answered is None or not answered.group(1).startswith("3"):
        return
    # ``from None``: the exception text can hold the tracking URI with its credentials.
    raise MlflowLinkError(
        f"the MLflow server answered with a redirect (HTTP {answered.group(1)}), which is "
        "not followed. Give as tracking_uri the address it redirects to, for example "
        f"https:// where a proxy redirects http://. {left_behind}"
    ) from None


def _refuse_databricks(client: object, tracking_uri: str | None) -> None:
    """Raise when the requests would be Databricks ones, where a redirect cannot be stopped.

    With a *client* its own address counts; *tracking_uri* then only labels the receipt.
    """
    target = tracking_uri if client is None else getattr(client, "tracking_uri", None)
    if not isinstance(target, str):
        return
    # A Unity Catalog address names its server after ``uc:``.
    address = target[3:] if target.lower().startswith("uc:") else target
    try:
        scheme = urlsplit(address).scheme
    except ValueError:  # malformed: MLflow refuses it
        scheme = ""
    if scheme.startswith("databricks") or address.startswith("databricks"):
        raise MlflowLinkError(
            "a Databricks tracking or registry URI is refused: MLflow can send requests with the "
            "Databricks SDK, which may follow redirects whatever NovaFabric sets"
        )


def _read_run(
    client: TrackingClient, run_id: str, left_behind: str | None = None
) -> tuple[dict[str, str], str, str] | None:
    """``(tags, status, lifecycle stage)`` or None when the run cannot be read.

    With *left_behind*, a redirect answer raises and the message ends with it.
    """
    try:
        run = client.get_run(run_id)
        return dict(run.data.tags), str(run.info.status), str(run.info.lifecycle_stage)
    except Exception as exc:  # noqa: BLE001 — third-party client; any failure is "unavailable"
        # The exception text can hold the tracking URI with its credentials.
        _log.warning("mlflow_get_run_failed", extra={"error_type": type(exc).__name__})
        if left_behind is not None:
            _refuse_redirect(exc, left_behind)
        return None


@contextmanager
def _exclusive_lock(path: Path) -> Iterator[Literal["busy", "unavailable"] | None]:
    """Yield ``None`` while this caller holds ``flock`` on *path*, else why it does not.

    Never waits. The file is never removed: unlinking it would let a later writer lock a
    different file. It is opened for writing because an exclusive ``flock`` over NFS
    needs that. Without ``fcntl`` nothing is locked and the caller may write.
    """
    if fcntl is None:
        yield None
        return
    try:
        fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW, 0o666)
    except OSError as exc:
        _log.warning("mlflow_lock_failed", extra={"error_type": type(exc).__name__})
        yield "unavailable"
        return
    try:
        refused: Literal["busy", "unavailable"] | None = None
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            refused = "busy"
        except OSError as exc:  # e.g. a mount with locking switched off
            _log.warning("mlflow_lock_failed", extra={"error_type": type(exc).__name__})
            refused = "unavailable"
        yield refused
    finally:
        os.close(fd)


def link_run(
    capsule_dir: str | Path,
    mlflow_run_id: str,
    *,
    tracking_uri: str | None = None,
    client: TrackingClient | None = None,
    dry_run: bool = True,
) -> MlflowLinkReceipt:
    """Link *mlflow_run_id* to the capsule at *capsule_dir*; see the module docstring.

    An existing allowlisted tag with a different value is a ``conflict`` and
    nothing is written. A finished run can still be tagged; a deleted run is not.
    With ``dry_run=False`` the run is read and written under the link lock (see the
    module docstring).
    A remote failure is reported in ``status``; a redirect whose status MLflow reports
    raises instead.

    Raises:
        MlflowLinkError: bad run id, unusable capsule or invalid seal, ``mlflow``
            not installed or rejecting ``tracking_uri``, ``dry_run=False`` with no
            destination, a Databricks destination, or a redirect answer.
    """
    if not _ID_RE.fullmatch(mlflow_run_id):
        raise MlflowLinkError(f"not an MLflow run id: {mlflow_run_id[:64]!r}")
    _refuse_databricks(client, tracking_uri)
    capsule_run_id, digest, seal, _ = _capsule_identity(Path(capsule_dir))
    if client is None and tracking_uri is not None:
        client = _default_client(tracking_uri)
    if client is None and not dry_run:
        raise MlflowLinkError("dry_run=False needs a client or a tracking_uri")

    def receipt(
        status: LinkStatus, run_status: str | None = None, written: tuple[str, ...] = ()
    ) -> MlflowLinkReceipt:
        return MlflowLinkReceipt(
            status=status,
            mlflow_run_id=mlflow_run_id,
            mlflow_source=_describe_source(tracking_uri),
            mlflow_run_status=run_status,
            capsule_run_id=capsule_run_id,
            capsule_digest=digest,
            seal_status=seal,
            tags_written=written,
            created_at=datetime.now(timezone.utc).isoformat(),
        )

    if client is None:
        return receipt("local_only")
    wanted = {TAG_CAPSULE_DIGEST: digest, TAG_CAPSULE_RUN_ID: capsule_run_id}

    def link() -> MlflowLinkReceipt:
        with _quiet_mlflow(redirects=False):
            return _link_to(client, mlflow_run_id, wanted, dry_run, receipt)

    if dry_run:
        return link()
    # mlflow_run_id matched _ID_RE, so it is a plain file name part.
    lock = Path(capsule_dir).resolve().parent / f".{mlflow_run_id}.mlflow-link.lock"
    with _exclusive_lock(lock) as refused:
        if refused:
            return receipt("link_in_progress" if refused == "busy" else "lock_unavailable")
        return link()


def _link_to(
    client: TrackingClient,
    mlflow_run_id: str,
    wanted: dict[str, str],
    dry_run: bool,
    receipt: Callable[..., MlflowLinkReceipt],
) -> MlflowLinkReceipt:
    """Read the run and, unless *dry_run*, write the missing tags."""
    run = _read_run(client, mlflow_run_id, "No tag was written.")
    if run is None:
        return receipt("run_unavailable")
    tags, run_status, stage = run
    if stage == "deleted":
        return receipt("run_deleted", run_status)
    if any(key in tags and tags[key] != value for key, value in wanted.items()):
        return receipt("conflict", run_status)
    missing = [key for key in TAG_ALLOWLIST if key not in tags]
    if not missing:
        return receipt("already_linked", run_status)
    if dry_run:
        return receipt("dry_run", run_status)

    written: list[str] = []
    for key in missing:
        try:
            client.set_tag(mlflow_run_id, key, wanted[key])
        except Exception as exc:  # noqa: BLE001 — third-party client, e.g. write denied
            _log.warning("mlflow_set_tag_failed", extra={"error_type": type(exc).__name__})
            done = ", ".join(written) or "none"
            _refuse_redirect(exc, f"Tags written before this one: {done}.")
            return receipt("write_failed", run_status, tuple(written))
        written.append(key)
    after = _read_run(
        client, mlflow_run_id, f"Tags written and not read back: {', '.join(written)}."
    )
    if after is None:
        return receipt("readback_failed", run_status, tuple(written))
    if any(after[0].get(key) != value for key, value in wanted.items()):
        return receipt("readback_mismatch", after[1], tuple(written))
    return receipt("published", after[1], tuple(written))


def write_receipt(
    receipt: MlflowLinkReceipt, path: str | Path, *, capsule_dir: str | Path
) -> Path:
    """Save *receipt* to a new file outside the capsule; never overwrites one."""
    from novafabric.capsule._manifest_write import check_export_target  # noqa: PLC0415

    check_export_target(path)
    target = Path(path)
    if target.resolve().is_relative_to(Path(capsule_dir).resolve()):
        raise MlflowLinkError("a receipt is not written inside the capsule it names")
    try:
        with target.open("x", encoding="utf-8") as handle:
            handle.write(receipt.model_dump_json(indent=2) + "\n")
    except OSError as exc:
        raise MlflowLinkError(f"cannot write receipt {target}: {exc}") from exc
    return target


def read_receipt(path: str | Path) -> MlflowLinkReceipt:
    """Load a receipt written by :func:`write_receipt`."""
    try:
        with Path(path).open("rb") as handle:
            raw = handle.read(_MAX_RECEIPT_BYTES + 1)
        if len(raw) > _MAX_RECEIPT_BYTES:
            raise MlflowLinkError(f"{path} is too large to be a link receipt")
        return MlflowLinkReceipt.model_validate_json(raw)
    except (OSError, ValidationError) as exc:
        raise MlflowLinkError(f"cannot read receipt {path}: {exc}") from exc


def check_link(
    receipt: MlflowLinkReceipt,
    capsule_dir: str | Path,
    *,
    client: TrackingClient | None = None,
) -> LinkCheck:
    """Compare the capsule, and the run's tags when *client* is given, with *receipt*.

    Read-only. Raises :class:`MlflowLinkError` for an unusable capsule, a seal that no
    longer verifies, or a Databricks *client*.
    """
    _refuse_databricks(client, None)
    capsule_run_id, digest, _, _ = _capsule_identity(Path(capsule_dir))
    matches = capsule_run_id == receipt.capsule_run_id and digest == receipt.capsule_digest
    state: TagState = "not_checked"
    if client is not None:
        with _quiet_mlflow(redirects=False):
            run = _read_run(client, receipt.mlflow_run_id)
        if run is None:
            state = "unavailable"
        else:
            expected = {
                TAG_CAPSULE_DIGEST: receipt.capsule_digest,
                TAG_CAPSULE_RUN_ID: receipt.capsule_run_id,
            }
            found = {key: run[0].get(key) for key in TAG_ALLOWLIST}
            if any(value is not None and value != expected[key] for key, value in found.items()):
                state = "differs"
            elif any(value is None for value in found.values()):
                state = "missing"
            else:
                state = "matches"
    return LinkCheck(capsule_matches=matches, tag_state=state)
