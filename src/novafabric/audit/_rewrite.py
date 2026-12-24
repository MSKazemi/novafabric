"""One chained audit entry for a command that changes a stored capsule in place."""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from ._log import AuditLog, storable
from ._models import AuditEventType
from ._paths import resolve_audit_log_path
from ._room import audit_room


class RewriteNotRecordableError(Exception):
    """The audit log cannot take the entry, so the change was not started."""


class RewriteUnrecordedError(Exception):
    """The change was made and its entry could not be written; the message holds it."""


@contextmanager
def recorded_rewrite(capsule: Path, *, command: str, actor: str) -> Iterator[dict[str, Any]]:
    """Run the block, then append one ``capsule.rewrite`` entry for *capsule*.

    The block adds what it replaced to the yielded details. The entry is also written
    when the block raises, with ``completed: false``: some files may be changed by then.

    Raises:
        RewriteNotRecordableError: before the block; nothing was changed.
        RewriteUnrecordedError: after the block; the change stands.
    """
    log_path = resolve_audit_log_path()
    details: dict[str, Any] = {
        "command": command,
        "capsule_dir": str(capsule.parent),
        "completed": False,
    }
    # Read before the block, which may change the manifest. The entry is filed under the
    # folder name, which another run can have too; this says which run it is about.
    run_id = _run_id(capsule)
    if run_id is not None:
        details["run_id"] = run_id
    started = False
    try:
        with audit_room(log_path):
            started = True
            yield details
        details["completed"] = True
    except OSError as exc:
        if started:
            raise
        raise RewriteNotRecordableError(
            f"the audit log {log_path} cannot take the entry that records the change: {exc}"
        ) from exc
    finally:
        if started:
            _append(log_path, capsule.name, actor, details)


def _run_id(capsule: Path) -> str | None:
    from novafabric._bounded_yaml import YamlLimitError  # noqa: PLC0415
    from novafabric.kg.capsule_ingest import recorded_run_id  # noqa: PLC0415

    try:
        return recorded_run_id(capsule)
    except YamlLimitError:
        return None


def _append(log_path: Path, resource_id: str, actor: str, details: dict[str, Any]) -> None:
    event = AuditEventType.CAPSULE_REWRITE
    try:
        AuditLog(log_path).append(
            event_type=event, actor=actor, resource_id=resource_id, details=details
        )
    except Exception as exc:  # noqa: BLE001 - whatever it is, the change stands: keep a record
        record = {
            "event_type": event.value,
            "resource_id": resource_id,
            "actor": actor,
            "details": details,
        }
        raise RewriteUnrecordedError(
            storable(
                f"{resource_id} was changed, but the audit log {log_path} did not take the "
                f"entry: {exc}. Keep this record of it: {json.dumps(record, default=str)}"
            )
        ) from exc
