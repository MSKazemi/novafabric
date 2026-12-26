"""The holds that retention bindings place (``legal_hold: true``, ADR-0134, experimental).

A registry hold (:mod:`novafabric.retention.holds`) covers every capsule. A binding's hold
covers the capsules that its ``match`` selects, whichever registry, command or route is
about to destroy them: a capsule belongs to no registry. It is matched as the sweep matches
(:func:`~novafabric.retention.sweep.matches`), whatever the binding's window.

Policies and capsules are read on every call, right before the caller acts. In doubt it
holds: a binding whose hold cannot be read, a capsule whose manifest cannot be read, a
capsule store that is not there, and a capsule whose subjects cannot be told. A mistake in a
binding that is readably off, or readably holds nothing, blocks nothing here.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Iterable
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING

import yaml
from pydantic import TypeAdapter, ValidationError

from novafabric import _bounded_yaml, _paths
from novafabric.retention.holds import (
    CORRUPT_HOLD_PREFIX,
    HoldLocations,
    unresolved_link_on_path,
)
from novafabric.retention.models import RetentionBinding
from novafabric.retention.sweep import covers, scan_capsules
from novafabric.storage._retention import read_policy_text

if TYPE_CHECKING:
    from novafabric.retention.models import SweepItem
    from novafabric.server.capsule_delete import DeleteBlockedError

#: ``binding:<registry>/<binding id>`` names a binding's hold in a refusal.
BINDING_HOLD_PREFIX = "binding:"

_Holding = list[tuple[str, RetentionBinding]]

log = logging.getLogger(__name__)

#: A flag as the binding model reads it (``no``, ``off`` and ``0`` are false).
_FLAG: TypeAdapter[bool] = TypeAdapter(bool)


def _locations(extra_roots: Iterable[Path]) -> HoldLocations:
    if isinstance(extra_roots, HoldLocations):
        return extra_roots
    return HoldLocations(roots=extra_roots)


def _unreadable(path: Path, binding: str, problem: str) -> DeleteBlockedError:
    """The refusal for a binding of *path* whose hold cannot be read."""
    from novafabric.server.capsule_delete import DeleteBlockedError  # noqa: PLC0415

    registry = path.parent.name
    return DeleteBlockedError(
        f"retention_policy_unavailable: registry '{registry}', binding '{binding}': "
        f"{problem} (fail closed; repair {path})",
        code="retention_policy_unavailable",
        details={
            "policy": str(path),
            "registry": registry,
            "binding": binding,
            "reason": problem,
        },
    )


def _reads_false(value: object) -> bool:
    try:
        return not _FLAG.validate_python(value)
    except ValidationError:
        return False


def _holding_in(path: Path) -> list[RetentionBinding]:
    """The enabled ``legal_hold`` bindings of one policy copy.

    A binding that is readably disabled, or readably does not hold, is not looked at
    further: a mistake in it is the sweep's to report. One without ``legal_hold`` that has
    a key the model does not know, at any depth, may have misspelt or misplaced it.

    Raises:
        DeleteBlockedError: ``retention_policy_unavailable``.
    """
    try:
        data = _bounded_yaml.safe_load(read_policy_text(path))
    except (OSError, ValueError, yaml.YAMLError, RecursionError) as exc:
        raise _unreadable(path, "*", type(exc).__name__) from exc
    entries = data.get("bindings") if isinstance(data, dict) else None
    if not entries:
        return []
    if not isinstance(entries, list):
        raise _unreadable(path, "*", "'bindings' is not a list")
    found = []
    for number, entry in enumerate(entries, 1):
        if not isinstance(entry, dict):
            raise _unreadable(path, f"#{number}", "not a mapping")
        if _reads_false(entry.get("enabled", True)):
            continue
        absent = "legal_hold" not in entry
        if not absent and _reads_false(entry["legal_hold"]):
            continue
        try:
            binding = RetentionBinding.model_validate(entry)
        except ValidationError as exc:
            # A key the model does not know, at any depth, may be the flag: misspelt or
            # indented under ``match``.
            if absent and not any(e["type"] == "extra_forbidden" for e in exc.errors()):
                continue
            problem = "; ".join(
                f"{'.'.join(str(part) for part in error['loc'])}: {error['msg']}"
                for error in exc.errors()
            )
            name = entry.get("id")
            raise _unreadable(
                path, name if isinstance(name, str) else f"#{number}", problem
            ) from exc
        if binding.legal_hold:
            found.append(binding)
    return found


def _holding_bindings(store: Path, locations: HoldLocations) -> _Holding:
    """Every enabled ``legal_hold`` binding of every registry, under its hold id.

    Raises:
        DeleteBlockedError: ``retention_policy_unavailable``: a policy, or whether one
            of its bindings holds, cannot be read.
    """
    from novafabric.server.capsule_delete import registry_policies  # noqa: PLC0415

    return [
        (f"{BINDING_HOLD_PREFIX}{path.parent.name}/{binding.id}", binding)
        for path, _ in registry_policies(store, locations=locations)
        for binding in _holding_in(path)
    ]


def _cannot_tell(exc: DeleteBlockedError) -> dict[str, str]:
    """The hold that stands for what could not be read, and why, without a server path."""
    log.warning("retention bindings: %s", exc)
    registry = exc.details.get("registry")
    if registry is None:  # the policy file itself, not one of its bindings
        registry = Path(str(exc.details.get("policy", "*"))).parent.name
    binding = exc.details.get("binding")
    if binding is None:
        return {
            f"{CORRUPT_HOLD_PREFIX}{registry}": (
                f"the retention policy of registry '{registry}' cannot be read"
            )
        }
    return {
        f"{CORRUPT_HOLD_PREFIX}{registry}/{binding}": (
            f"registry '{registry}', binding '{binding}': {exc.details['reason']}"
        )
    }


def _named(holding: _Holding) -> dict[str, str]:
    return dict.fromkeys(
        (hold_id for hold_id, _ in holding), "legal_hold of a retention binding"
    )


def _covering(holding: _Holding, item: SweepItem) -> _Holding:
    now = datetime.now(tz=timezone.utc)
    return [(hold_id, binding) for hold_id, binding in holding if covers(binding, item, now)]


def holds_on_capsule(run_dir: Path, *, extra_roots: Iterable[Path] = ()) -> list[str]:
    """The ids of the binding holds on the capsule in *run_dir*; none when nothing is there.

    A directory whose manifest is missing or cannot be read is under every binding hold.

    Raises:
        DeleteBlockedError: ``retention_policy_unavailable``.
    """
    locations = _locations(extra_roots)
    holding = _holding_bindings(run_dir.parent, locations)
    if not holding or not os.path.lexists(run_dir):
        return []
    found = scan_capsules(run_dir.parent, only=[run_dir.name])
    if found.unreadable or not found.items:
        return list(_named(holding))
    return list(_named(_covering(holding, found.items[0])))


def all_binding_holds(*, extra_roots: Iterable[Path] = ()) -> dict[str, str]:
    """Every binding hold and why, for a key that names no capsule (a tenant's key).

    What cannot be read is reported as a ``__corrupt__:`` hold.
    """
    from novafabric.server.capsule_delete import DeleteBlockedError  # noqa: PLC0415

    locations = _locations(extra_roots)
    try:
        return _named(_holding_bindings(_paths.default_capsule_dir(), locations))
    except DeleteBlockedError as exc:
        return _cannot_tell(exc)


def _erased_refs() -> set[str]:
    """The subject references of the completed erasures that the audit log records."""
    from novafabric.audit import (  # noqa: PLC0415
        AuditEventType,
        AuditLog,
        resolve_audit_log_path,
    )

    try:
        return {
            ref
            for entry in AuditLog(resolve_audit_log_path()).query()
            if entry.event_type == AuditEventType.ERASURE_REQUEST
            and entry.details.get("state") == "COMPLETED"
            and isinstance(ref := entry.details.get("subject_ref"), str)
        }
    except Exception as exc:  # noqa: BLE001 — unknown: no reference counts as erased
        log.warning("retention bindings: the audit log cannot be read: %s", exc)
        return set()


def holds_on_subject(
    subject_id: str,
    *,
    extra_roots: Iterable[Path] = (),
    known_subjects: Iterable[str] = (),
    stores: Iterable[Path] | None = None,
    other_stores: Iterable[Path] = (),
    pepper: bytes | None = None,
) -> dict[str, str]:
    """The binding holds that keep the key of *subject_id*, and why.

    A key is kept while a held capsule carries the subject, or may: its
    ``redaction_manifest.json`` cannot be read, or it names a subject by an HMAC that
    cannot be told apart from this one. It can when the HMAC, keyed with *pepper*
    (default: ``NOVA_PII_PEPPER``), is that of one of *known_subjects* (the subjects with a
    key) or of a completed erasure in the audit log; so no pepper and a wrong pepper keep
    the key. A capsule that cannot be read keeps every key while any binding holds.

    *stores* are the capsule stores that must be there: one that is missing keeps every
    key too. The default is the stores a
    :class:`~novafabric.retention.holds.HoldLocations` in *extra_roots* was made for, and
    the configured store when ``NOVAFABRIC_CAPSULE_DIR`` names it or there is no other.
    *other_stores*, and the configured store, are searched as well when they are there.
    """
    from novafabric.pii.envelope import subject_ref  # noqa: PLC0415
    from novafabric.server.capsule_delete import DeleteBlockedError  # noqa: PLC0415

    locations = _locations(extra_roots)
    configured = _paths.default_capsule_dir()
    if stores is None:
        required = locations.stores()
        if os.environ.get("NOVAFABRIC_CAPSULE_DIR", "").strip() or not required:
            required.append(configured)
    else:
        required = list(stores)
    try:
        holding = _holding_bindings(configured, locations)
    except DeleteBlockedError as exc:
        return _cannot_tell(exc)
    if not holding:
        return {}
    pepper = pepper or os.environ.get("NOVA_PII_PEPPER", "").encode() or None
    ref, explained = None, set()
    if pepper is not None:
        ref = subject_ref(pepper, subject_id)
        explained = {subject_ref(pepper, known) for known in known_subjects} | _erased_refs()
    held: dict[str, str] = {}
    for store in dict.fromkeys([*required, configured, *other_stores]):
        # Not there: its capsules cannot be looked at, so none of them is known to be free.
        if unresolved_link_on_path(store) is not None or (
            store in required and not os.path.isdir(store)
        ):
            return _named(holding)
        found = scan_capsules(store)
        if found.unreadable:
            return _named(holding)
        for item in found.items:
            refs = set(item.pii_subject_refs)
            other = item.other_manifest
            if (
                item.redaction_manifest_error is not None
                or item.other_manifest_error is not None
                or item.pii_subject_id == subject_id
                or (other is not None and other.pii_subject_id == subject_id)
                or (refs and (ref is None or ref in refs or not refs <= explained))
            ):
                held.update(_named(_covering(holding, item)))
    return held
