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
"""Retention sweep planner (ADR-0134 D2/D3/D4): pure due-ness + hold logic.

The planner is a stateless function over ground truth: items, bindings, and
the hold context. The dry-run preview (``nova retention plan``) and the real
run (``nova retention apply``) share this exact code path (ADR-0134 D3).

Safety invariant (D4, fixed, not configurable): a WORM/legal hold always
wins. No action — not even ``crypto-shred`` — is applied to an item whose
WORM ``locked_until`` is in the future or whose registry has an active legal
hold, and no ``purge`` or ``crypto-shred`` runs while any registry has one, or for
an item that is locked in any registry. Such items are recorded ``skipped`` and never
silently dropped.
"""

from __future__ import annotations

import fnmatch
import json
import logging
import os
import stat
from collections.abc import Collection, Iterable
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal, Mapping

import yaml
from pydantic import BaseModel, Field, ValidationError

from novafabric import _bounded_yaml
from novafabric._capsule_fs import (
    CapsuleEntryError,
    read_capsule_file,
    read_capsule_text,
)
from novafabric.retention.models import (
    ACTION_SEVERITY,
    Decision,
    ManifestName,
    PlannedDecision,
    RetentionAction,
    RetentionBinding,
    SweepItem,
    SweepOptions,
)
from novafabric.retention.windows import compute_due_at
from novafabric.retention.worm_state import names_another_run, worm_hold
from novafabric.storage._retention import read_policy_text

log = logging.getLogger(__name__)

#: Marker file written into a capsule directory by the ``expire-metadata`` action.
EXPIRED_MARKER = "retention-expired.json"
#: Legacy manifest (``CapsuleWriter``); always acted on by ``apply``.
MANIFEST_JSON: ManifestName = "capsule.json"
#: Manifest ``nova capture`` and the adapters write; acted on only on opt-in.
MANIFEST_YAML: ManifestName = "capsule.yaml"
#: ADR-0314 per-capsule PII bookkeeping (``nova capture --pii-subject``).
REDACTION_MANIFEST = "redaction_manifest.json"
#: Upper bound on any one capsule file the sweep reads (manifest, bookkeeping).
MAX_SWEEP_FILE_BYTES = 32 * 1024 * 1024


class HoldContext(BaseModel):
    """Registry-level hold state consulted before any action (ADR-0031/D4)."""

    active_hold_ids: list[str] = Field(default_factory=list)
    #: Active holds on **any** registry. A capsule belongs to no registry, so these
    #: stop a purge or a crypto-shred whichever registry the sweep runs for.
    purge_hold_ids: list[str] = Field(default_factory=list)
    deletion_mode: Literal["defensible", "prohibited"] = "defensible"
    worm_locks: Mapping[str, datetime] = Field(default_factory=dict)
    #: The locks of every registry, for a crypto-shred. ``None``: :attr:`worm_locks`.
    #: (A purge is checked against every registry by the executor, in the preview too.)
    shred_worm_locks: Mapping[str, datetime] | None = None
    #: Why :attr:`shred_worm_locks` could not be read: no crypto-shred is due.
    shred_worm_refusal: str | None = None
    #: The longest ``retention_days`` of the registry's policy copies: no purge before it.
    retention_days: int = 0


def load_bindings(policy_path: Path) -> list[RetentionBinding]:
    """Load the optional ``bindings:`` block from an ADR-0031 ``retention-policy.yaml``.

    A missing file or absent ``bindings:`` block yields ``[]`` — a registry
    with no bindings is swept for nothing (ADR-0134 D8).

    The file is read like every other policy reader (non-blocking, regular files
    only, size-capped), so a FIFO or device there refuses instead of hanging.

    Raises:
        ValueError: if the file exists but a binding is malformed.
        RetentionPolicyFileError: the entry is not a regular file, or too large.
    """
    if not policy_path.exists():
        return []
    data = _bounded_yaml.safe_load(read_policy_text(policy_path))
    if not isinstance(data, dict):
        return []
    raw = data.get("bindings") or []
    if not isinstance(raw, list):
        raise ValueError(
            f"malformed retention binding in {policy_path}: bindings is not a list"
        )
    try:
        bindings = [RetentionBinding.model_validate(b) for b in raw]
    except ValidationError as exc:
        raise ValueError(f"malformed retention binding in {policy_path}: {exc}") from exc
    seen: set[str] = set()
    for b in bindings:
        if b.id in seen:
            raise ValueError(f"duplicate binding id {b.id!r} in {policy_path}")
        seen.add(b.id)
    return bindings


def load_sweep_options(policy_path: Path) -> SweepOptions:
    """Load the optional top-level sweep switches from ``retention-policy.yaml``.

    A missing file or absent key yields the defaults (``include_capture_capsules:
    false``).

    Raises:
        ValueError: if the file sets a switch to a value of the wrong type.
        RetentionPolicyFileError: the entry is not a regular file, or too large.
    """
    if not policy_path.exists():
        return SweepOptions()
    data = _bounded_yaml.safe_load(read_policy_text(policy_path))
    if not isinstance(data, dict):
        return SweepOptions()
    try:
        return SweepOptions.model_validate(data)
    except ValidationError as exc:
        raise ValueError(f"malformed retention sweep option in {policy_path}: {exc}") from exc


def _parse_created_at(raw: object) -> datetime:
    """``created_at`` as an aware UTC datetime (YAML may already have parsed it)."""
    if isinstance(raw, datetime):
        created = raw
    elif isinstance(raw, str):
        created = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    else:
        raise TypeError(f"created_at is {type(raw).__name__}, not a timestamp")
    return created if created.tzinfo is not None else created.replace(tzinfo=timezone.utc)


def _read_manifest(manifest_path: Path) -> dict[str, object]:
    # No link, FIFO or device is followed, and the read is bounded (R6 helpers).
    text = read_capsule_text(
        manifest_path.parent,
        manifest_path.name,
        operation="a retention sweep",
        max_bytes=MAX_SWEEP_FILE_BYTES,
    )
    load = json.loads if manifest_path.name == MANIFEST_JSON else _bounded_yaml.safe_load
    data = load(text)
    if not isinstance(data, dict):
        raise TypeError("manifest is not a mapping")
    return data


class RedactionManifestUnreadableError(Exception):
    """A capsule's ``redaction_manifest.json`` exists but cannot be used.

    A link, a special file, an over-size or undecodable file, bad JSON, or JSON
    of the wrong shape. The subjects whose PII the capsule encrypted are then
    unknown, which is not the same as "none": a crypto-shred must not act on
    the capsule, nor destroy a key the capsule may still need.
    """

    def __init__(self, path: Path, reason: str) -> None:
        super().__init__(f"{path}: {reason}")
        self.path = path
        self.reason = reason


@dataclass(frozen=True)
class UnreadableCapsule:
    """A capsule directory whose manifest cannot be read: its contents are unknown."""

    path: Path
    reason: str

    @property
    def name(self) -> str:
        return self.path.name


@dataclass(frozen=True)
class CapsuleInventory:
    """Every capsule directory a sweep found, readable or not.

    ``items`` are the capsules the planner may act on. ``unreadable`` are
    directories with a manifest the sweep could not read: never acted on, but a
    crypto-shred is refused while any is present, because one of them may carry
    the subject whose key would be destroyed.
    """

    items: list[SweepItem]
    unreadable: list[UnreadableCapsule] = field(default_factory=list)


def _redaction_manifest_present(path: Path) -> bool:
    """True when any directory entry is at *path* (a dangling link included).

    Only a truly absent entry means "no bookkeeping"; an entry that cannot even
    be examined is unreadable bookkeeping, not absent bookkeeping.
    """
    try:
        os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError as exc:
        raise RedactionManifestUnreadableError(path, f"cannot be examined: {exc}") from exc
    return True


def _envelope_subject_refs(capsule_dir: Path) -> list[str]:
    """Subject HMACs whose PII ``nova capture --pii-subject`` encrypted in this capsule.

    Read from every ``redaction_manifest.json`` entry that does not say
    ``protection: mask`` (ADR-0314 D5; only capsules captured with ``--pii-subject``
    have them, and that capture writes ``envelope`` or ``mask`` in each entry). The
    raw subject id is never in the capsule; it is resolved against ``dek.db``
    with ``NOVA_PII_PEPPER`` at apply time. Absent bookkeeping yields ``[]``.

    Raises:
        RedactionManifestUnreadableError: the file is present but is a link, a
            special file, over-size, not UTF-8, not JSON, or not shaped as
            ``{"entries": [{...}, ...]}``, or an entry that may have used a key names
            no subject. "Unknown subjects" is never read as "none".
    """
    path = capsule_dir / REDACTION_MANIFEST
    if not _redaction_manifest_present(path):
        return []
    try:
        # No link, FIFO or device is followed, and the read is bounded (R6 helpers).
        text = read_capsule_text(
            capsule_dir,
            REDACTION_MANIFEST,
            operation="a retention sweep",
            max_bytes=MAX_SWEEP_FILE_BYTES,
        )
        data = json.loads(text)
    except (OSError, ValueError, RecursionError, CapsuleEntryError) as exc:
        # OSError includes a file removed between lstat and open: fail closed.
        raise RedactionManifestUnreadableError(path, str(exc)) from exc
    if not isinstance(data, dict):
        raise RedactionManifestUnreadableError(path, "not a JSON object")
    entries = data.get("entries")
    if not isinstance(entries, list):
        raise RedactionManifestUnreadableError(path, "'entries' is not a list")
    refs: set[str] = set()
    for entry in entries:
        if not isinstance(entry, dict):
            raise RedactionManifestUnreadableError(path, "an entry is not an object")
        if entry.get("protection") == "mask":
            continue  # the only word for "no key was used"
        ref = entry.get("subject_id_hmac")
        if not isinstance(ref, str) or not ref:
            raise RedactionManifestUnreadableError(path, "an entry not masked names no subject")
        refs.add(ref)
    return sorted(refs)


#: Plan / record reason for a binding not yet due by the sealed capsule's signed date.
SIGNED_WINDOW = "window_not_due_by_signed_date"
#: Plan / record reason for a sealed capsule whose seal digest a purge could not record.
NO_SEAL_DIGEST = "seal_root_digest_unavailable"
#: Plan / record reason for a capsule whose manifest names another run.
IDENTITY_MISMATCH = "identity_mismatch"
#: Plan / record reason for a NovaSeal-sealed capsule a purge leaves alone.
SEALED_SKIPPED = "sealed_capsule"


def _identity_error(data: Mapping[str, object], item_dir: Path) -> str | None:
    """``identity_mismatch: …`` when the manifest's ``run_id`` is not the directory name.

    WORM locks are keyed by run id while a purge removes the directory: a capsule
    whose manifest names another run would be looked up under the wrong key and
    could dodge its lock. Such a capsule is refused, never acted on. A manifest
    without a ``run_id`` is no mismatch, but any active WORM lock holds it.
    """
    raw = data.get("run_id")
    if not names_another_run(raw, item_dir.name):
        return None
    shown = str(raw)[:120]
    return f"{IDENTITY_MISMATCH}: manifest run_id {shown!r} is not the directory {item_dir.name!r}"


def _signed_created_at(item_dir: Path) -> datetime | None:
    """``created_at`` of the signed manifest, or now when it cannot be read."""
    from novafabric._capsule_manifest import (  # noqa: PLC0415
        CapsuleManifestError,
        read_capsule_manifest,
    )

    if not os.path.lexists(item_dir / ".seal"):
        return None
    try:
        manifest = read_capsule_manifest(item_dir, operation="a retention sweep")
        if manifest is not None and manifest.sealed:  # never the copy beside an empty .seal
            return _parse_created_at(manifest.data["created_at"])
    except (
        CapsuleManifestError, CapsuleEntryError, OSError, KeyError, TypeError, ValueError,
        RecursionError,
    ) as exc:
        log.warning("retention: no signed date for %s: %s", item_dir, exc)
    return datetime.now(tz=timezone.utc)


def is_sealed(item_dir: Path) -> bool:
    """The seal check ``nova capsule delete`` makes (a ``.seal/`` directory present)."""
    from novafabric.server.capsule_delete import sealed_capsule  # noqa: PLC0415

    return sealed_capsule(item_dir.parent, item_dir.name)


#: The sealed manifest: its DSSE payload is what the seal signs.
SEALED_MANIFEST = ".seal/manifest.dsse"


def read_seal_root_digest(item_dir: Path) -> str | None:
    """``sha256:<hex>`` of the DSSE payload of ``.seal/manifest.dsse``, or ``None``.

    The payload digest is the sealed capsule's id (ADR-0251 §2): it commits to
    the signed manifest and, through its ``evidence_digests``, to every sealed
    file. ``None`` when the envelope is absent, a link, special, over-size or
    undecodable; a purge then refuses to delete the capsule without it.
    """
    from novafabric.trust.novaseal.capsule_verify import derive_capsule_id  # noqa: PLC0415

    try:
        # No link, FIFO or device is followed, and the read is bounded (R6 helpers).
        data = read_capsule_file(
            item_dir,
            SEALED_MANIFEST,
            operation="a retention sweep",
            max_bytes=MAX_SWEEP_FILE_BYTES,
        )
    except (OSError, CapsuleEntryError) as exc:
        log.warning("retention: cannot read %s/%s: %s", item_dir, SEALED_MANIFEST, exc)
        return None
    digest = derive_capsule_id(data)
    return f"sha256:{digest}" if digest else None


#: Owner of the ``lost+found`` a file system makes.
_ROOT_UID = 0


def _file_systems_own(run_dir: Path) -> bool:
    """Whether *run_dir* is the ``lost+found`` that ``mkfs`` makes, closed to all but root.

    A capsule can have that name too. The real one is a directory of root, in the root of
    a mounted file system.
    """
    if run_dir.name != "lost+found":
        return False
    try:
        found = run_dir.lstat()
    except OSError:
        return False
    return (
        stat.S_ISDIR(found.st_mode)
        and found.st_uid == _ROOT_UID
        and os.path.ismount(run_dir.parent.resolve())
    )


def _hidden_capsules(
    capsule_dir: Path, listed: Collection[Path], only: Collection[str] | None = None
) -> list[UnreadableCapsule]:
    """The run directories not in *listed* that may still hold a capsule.

    ``Path.glob`` leaves these out without a word: a directory the sweep may not
    enter, and a link to one that is not there now (storage that is not mounted).
    So is a capture that stopped before it wrote its manifest: its text may already be
    encrypted, which only ``redaction_manifest.json`` shows.
    A capsule directory that cannot be listed is reported itself.
    """
    hidden = []
    try:
        run_dirs = (
            sorted(capsule_dir.iterdir()) if only is None else [capsule_dir / n for n in only]
        )
    except OSError as exc:
        log.warning("retention: cannot list %s: %s", capsule_dir, exc)
        return [UnreadableCapsule(path=capsule_dir, reason=str(exc)[:200])]
    for run_dir in run_dirs:
        if run_dir in listed:
            continue
        reason = None
        try:
            if stat.S_ISDIR(run_dir.stat().st_mode):
                for name in (MANIFEST_YAML, MANIFEST_JSON, REDACTION_MANIFEST):
                    with suppress(FileNotFoundError):
                        (run_dir / name).lstat()
                        reason = f"holds {name}, but no capsule manifest was found"
        except OSError as exc:
            if _file_systems_own(run_dir):
                continue
            reason = str(exc)[:200]
        if reason is not None:
            log.warning("retention: cannot look into %s: %s", run_dir, reason)
            hidden.append(UnreadableCapsule(path=run_dir, reason=reason))
    return hidden


def _manifest_paths(
    capsule_dir: Path, only: Collection[str] | None = None
) -> tuple[list[Path], list[Path]]:
    """One manifest per capsule directory; ``capsule.json`` wins when both exist.

    Preferring ``capsule.json`` keeps a directory that has both manifests swept
    exactly as before ``capsule.yaml`` was enumerated. The second list holds the
    linked run directories, which are never read through.
    """
    found: dict[Path, Path] = {}
    linked: set[Path] = set()
    for name in (MANIFEST_YAML, MANIFEST_JSON):  # JSON last, so it overrides
        manifests: Iterable[Path] = (
            capsule_dir.glob(f"*/{name}")
            if only is None
            else filter(os.path.lexists, (capsule_dir / run / name for run in only))
        )
        for manifest_path in manifests:
            if manifest_path.parent.is_symlink():
                # A linked run directory is not a capsule this sweep owns: never
                # expire, purge or shred through a link.
                log.warning("retention: skipping linked capsule dir %s", manifest_path.parent)
                linked.add(manifest_path.parent)
                continue
            found[manifest_path.parent] = manifest_path
    return [found[d] for d in sorted(found)], sorted(linked)


#: What a manifest that cannot be read raises: its capsule is never acted on.
_UNREADABLE_MANIFEST = (
    OSError, ValueError, KeyError, TypeError, RecursionError, yaml.YAMLError, CapsuleEntryError
)


def _matched_facts(data: Mapping[str, object], manifest: ManifestName) -> dict[str, Any]:
    """The fields of a :class:`SweepItem` that bindings and subjects are matched on."""
    metadata = data.get("metadata") or {}
    if not isinstance(metadata, dict):
        metadata = {}
    env = metadata.get("deployment_environment")
    if manifest == MANIFEST_YAML and env is None:
        env = data.get("deployment_environment")
    tags_raw = str(metadata.get("tags", ""))
    alias = data.get("alias")
    subject = metadata.get("pii_subject_id")
    return {
        "created_at": _parse_created_at(data["created_at"]),
        "manifest": manifest,
        "deployment_environment": str(env) if env is not None else None,
        "tags": {t.strip() for t in tags_raw.split(",") if t.strip()},
        "asset_ids": [str(alias)] if alias else [],
        "pii_subject_id": str(subject) if subject is not None else None,
    }


def _with_other_manifest(item: SweepItem, item_dir: Path) -> SweepItem:
    """*item*, read from ``capsule.json``, with what a ``capsule.yaml`` beside it says."""
    path = item_dir / MANIFEST_YAML
    if item.manifest != MANIFEST_JSON or not os.path.lexists(path):
        return item
    try:
        other = item.model_copy(update=_matched_facts(_read_manifest(path), MANIFEST_YAML))
    except _UNREADABLE_MANIFEST as exc:
        log.warning("retention: unreadable %s beside %s: %s", path, MANIFEST_JSON, exc)
        return item.model_copy(update={"other_manifest_error": str(exc)[:200]})
    return item.model_copy(update={"other_manifest": other})


def covers(binding: RetentionBinding, item: SweepItem, now: datetime) -> bool:
    """True when the ``legal_hold`` of *binding* holds *item*: :func:`matches`, in doubt too.

    Either manifest of the capsule may match, by its date on disk or by the signed one,
    and a second manifest that cannot be read holds.
    """
    if item.other_manifest_error is not None:
        return True
    views = [item] if item.other_manifest is None else [item, item.other_manifest]
    signed = item.signed_created_at
    if signed is not None:
        views += [view.model_copy(update={"created_at": signed}) for view in views]
    return any(matches(binding, view, now) for view in views)


def enumerate_capsules(capsule_dir: Path) -> list[SweepItem]:
    """The readable capsules under *capsule_dir* (:func:`scan_capsules` ``.items``).

    A crypto-shred must not use this alone: it drops the capsules whose manifest
    cannot be read, and a key shared with one of them is not safe to destroy.
    """
    return scan_capsules(capsule_dir).items


def folder_marks(capsule_dir: Path) -> dict[str, tuple[int, ...]]:
    """A mark of each entry of *capsule_dir*, by name.

    It changes when another directory takes the name, and when a file is added to the
    directory, removed or replaced; not when a file in it is written in place.

    Raises:
        OSError: *capsule_dir* cannot be listed.
    """
    marks: dict[str, tuple[int, ...]] = {}
    with os.scandir(capsule_dir) as entries:
        for entry in entries:
            try:
                found = entry.stat(follow_symlinks=False)
            except OSError:  # gone meanwhile, or closed: without a mark it is looked into
                marks[entry.name] = ()
                continue
            marks[entry.name] = (found.st_dev, found.st_ino, found.st_ctime_ns, found.st_mtime_ns)
    return marks


def arrived_since(
    capsule_dir: Path, known: Mapping[str, tuple[int, ...]], items: Iterable[SweepItem] = ()
) -> CapsuleInventory:
    """The capsules in *capsule_dir* that are not the ones a sweep has read.

    *known* has the :func:`folder_marks` of the capsules it read, made before it read them,
    and *items* what it read. A name alone does not do: another capsule can take it, and a
    capture that was not finished can add the subject.

    Only a directory without the same mark is read, so this can be asked before every key that
    a sweep destroys. A *capsule_dir* that cannot be listed is ``unreadable`` itself, one that
    is gone too: unlike :func:`scan_capsules`, this is asked about a store that was there.
    """
    try:
        marks = folder_marks(capsule_dir)
    except OSError as exc:
        return CapsuleInventory([], [UnreadableCapsule(capsule_dir, str(exc)[:200])])
    new = sorted(name for name, mark in marks.items() if not mark or known.get(name) != mark)
    if not new:
        return CapsuleInventory(items=[])
    found = scan_capsules(capsule_dir, only=new)
    before = {item.item_id: item for item in items}
    return CapsuleInventory(
        [item for item in found.items if not _is_same(item, before.get(item.item_id))],
        found.unreadable,
    )


def _is_same(item: SweepItem, before: SweepItem | None) -> bool:
    """Whether *item* reads as it did *before*; the sweep itself may have marked it expired."""
    return before is not None and item == before.model_copy(update={"expired": item.expired})


def scan_capsules(
    capsule_dir: Path, *, only: Collection[str] | None = None
) -> CapsuleInventory:
    """Inventory sweepable capsules: ``<capsule_dir>/<run_id>/capsule.{json,yaml}``.

    An item's id is its directory name. A manifest whose ``run_id`` differs
    carries ``identity_error`` and is refused by :func:`plan_sweep`; ``sealed``
    records a NovaSeal ``.seal/`` directory.

    Matching attributes are read from the capsule manifest:
    ``deployment_environment`` (``metadata.deployment_environment`` in
    ``capsule.json``; top-level, as ``nova capture`` writes it, in
    ``capsule.yaml``), ``metadata.tags`` (comma-separated),
    ``metadata.pii_subject_id`` (crypto-shred subject), the envelope subject
    refs in ``redaction_manifest.json``, and ``alias`` (matched by the ``asset``
    predicate). Each item records which manifest it came from: whether ``apply``
    may act on a ``capsule.yaml`` capsule is decided by the policy
    (:func:`split_by_scope`).

    A capsule whose manifest or directory cannot be read is never an item — a
    broken capsule is never deleted by accident — but it is listed in ``unreadable``, so a
    crypto-shred can tell "no other capsule carries this subject" from "some
    capsule could not be read". So is a directory with a ``redaction_manifest.json``
    and no capsule manifest (a capture that did not finish). An item whose
    ``redaction_manifest.json`` is present but unusable carries
    ``redaction_manifest_error``. A linked run
    directory holding a manifest is never followed: it is listed in
    ``unreadable`` too, and so is *capsule_dir* itself when the look at it is denied.

    *only*: the names of the run directories to look at, instead of all.
    """
    inventory = CapsuleInventory(items=[])
    # Not Path.is_dir(): it hides a denied look or raises it, by Python version.
    try:
        if not stat.S_ISDIR(capsule_dir.stat().st_mode):
            return inventory
    except (FileNotFoundError, NotADirectoryError):
        return inventory
    except OSError as exc:
        log.warning("retention: cannot look at %s: %s", capsule_dir, exc)
        inventory.unreadable.append(UnreadableCapsule(path=capsule_dir, reason=str(exc)[:200]))
        return inventory
    items = inventory.items
    manifest_paths, linked = _manifest_paths(capsule_dir, only)
    # A linked run directory is never read through, so its subjects are unknown.
    inventory.unreadable.extend(
        UnreadableCapsule(path=d, reason="linked capsule directory (not followed)")
        for d in linked
    )
    listed = {*linked, *(path.parent for path in manifest_paths)}
    inventory.unreadable.extend(_hidden_capsules(capsule_dir, listed, only))
    for manifest_path in manifest_paths:
        manifest: ManifestName = (
            MANIFEST_JSON if manifest_path.name == MANIFEST_JSON else MANIFEST_YAML
        )
        try:
            data = _read_manifest(manifest_path)
            facts = _matched_facts(data, manifest)
        except _UNREADABLE_MANIFEST as exc:
            # A name that is not UTF-8 cannot be written to a UTF-8 log as it is.
            shown = f"{manifest_path}: {exc}".encode("utf-8", "backslashreplace")
            log.warning("retention: skipping unreadable capsule %s", shown.decode("utf-8"))
            inventory.unreadable.append(
                UnreadableCapsule(path=manifest_path.parent, reason=str(exc)[:200])
            )
            continue
        item_dir = manifest_path.parent
        refs_error: str | None = None
        try:
            refs = _envelope_subject_refs(item_dir)
        except RedactionManifestUnreadableError as exc:
            log.warning("retention: unreadable %s: %s", exc.path, exc.reason)
            refs, refs_error = [], exc.reason[:200]
        item = SweepItem(
            # The directory name, never the manifest's run_id: the purge removes
            # the directory, so the WORM lock lookup, the receipt name and the
            # audit record must all key on it (see identity_error).
            item_id=item_dir.name,
            identity_error=_identity_error(data, item_dir),
            sealed=is_sealed(item_dir),
            signed_created_at=_signed_created_at(item_dir),
            path=item_dir,
            pii_subject_refs=refs,
            redaction_manifest_error=refs_error,
            # Not followed: a linked marker is an entry of that name, as a .seal is.
            expired=os.path.lexists(item_dir / EXPIRED_MARKER),
            **facts,
        )
        items.append(_with_other_manifest(item, item_dir))
    return inventory


def unreadable_since(
    before: CapsuleInventory, now: CapsuleInventory
) -> list[UnreadableCapsule]:
    """``now.unreadable``, and the capsules of *before* that are gone or changed.

    What is gone may only have been moved (storage that went away looks the same), so
    whose key it needs is unknown. That holds for one that could not be read before, too:
    nobody ever saw whose data it is.
    """
    unreadable = {u.path for u in now.unreadable}
    found = {item.path: item for item in now.items}
    changed = [
        UnreadableCapsule(u.path, "gone since the plan was made")
        for u in before.unreadable
        if u.path not in unreadable and u.path not in found
    ]
    for item in before.items:
        if item.path is None or item.path in unreadable:
            continue
        same = found.get(item.path)
        if same is None:
            changed.append(UnreadableCapsule(item.path, "gone since the plan was made"))
        elif _shred_facts(same) != _shred_facts(item):
            changed.append(UnreadableCapsule(item.path, "changed since the plan was made"))
    return [*now.unreadable, *changed]


def _shred_facts(item: SweepItem) -> tuple[object, ...]:
    """What decides whether a crypto-shred of *item* is due, and whose key it is."""
    return (
        item.created_at,
        item.pii_subject_id,
        item.pii_subject_refs,
        item.redaction_manifest_error is None,
        item.deployment_environment,
        item.tags,
        item.asset_ids,
    )


def changed_since_planned(item: SweepItem) -> bool:
    """Whether the capsule of *item* no longer reads as it did when the plan was made.

    A change can put it under a binding that holds it. One that cannot be read counts as
    changed; one that is gone does not, as nothing of it is left to destroy.
    """
    if item.path is None or not item.path.exists():
        return False
    found = scan_capsules(item.path.parent, only=[item.path.name]).items
    return not (found and _is_same(found[0], item))


#: An action that was due when the plan was made and is not when it is applied.
NO_LONGER_DUE = "no_longer_due: the capsule or the policy changed since the plan was made"


def shreds_due_in_both(
    plan: list[PlannedDecision], again: list[PlannedDecision]
) -> list[PlannedDecision]:
    """*plan* with only the crypto-shreds that *again*, the same plan made later, has too.

    The others are held, with the reason *again* gives when it has one. What is due only
    in *again* is left out: nobody was asked about it. The other actions stay as they are;
    each is checked again right before it is done (the policy and the capsule too), and
    concerns one capsule only.
    """
    later = {d.item.item_id: d for d in again}
    both = []
    for decision in plan:
        if (
            decision.decision is Decision.DUE
            and decision.action is RetentionAction.CRYPTO_SHRED
        ):
            now = later.get(decision.item.item_id)
            if now is not None and (
                now.action is RetentionAction.CRYPTO_SHRED or now.decision is Decision.ERROR
            ):
                decision = now
            else:
                decision = decision.model_copy(
                    update={"decision": Decision.HELD, "reason": NO_LONGER_DUE}
                )
        both.append(decision)
    return both


def split_by_scope(
    plan: list[PlannedDecision], options: SweepOptions
) -> tuple[list[PlannedDecision], list[PlannedDecision]]:
    """Split *plan* into ``(acted_on, excluded)`` by the policy's sweep options.

    Without ``include_capture_capsules: true`` every ``capsule.yaml`` decision is
    excluded: ``apply`` never acts on it and records nothing for it, while
    ``plan``/``status`` still report it. Holds were already resolved by
    :func:`plan_sweep` identically for both manifests.
    """
    if options.include_capture_capsules:
        return list(plan), []
    acted = [d for d in plan if d.item.manifest != MANIFEST_YAML]
    excluded = [d for d in plan if d.item.manifest == MANIFEST_YAML]
    return acted, excluded


def capture_exclusion_notice(
    enumerated: int, excluded_decisions: int, policy_path: Path
) -> str | None:
    """Operator notice for capture capsules ``apply`` will not act on, or ``None``."""
    if enumerated == 0:
        return None
    return (
        f"{enumerated} capture capsule(s) (capsule.yaml, written by `nova capture` and "
        f"the framework adapters) are excluded from `nova retention apply`; "
        f"{excluded_decisions} of them match a binding now. To let apply act on them, "
        f"add `include_capture_capsules: true` to {policy_path}."
    )


def within_retention(created_at: datetime, retention_days: int, now: datetime) -> bool:
    """True while an item is younger than the policy's ``retention_days``.

    Whole days, as ``nova capsule delete`` counts them; compared as integers so a
    "keep forever" number cannot overflow.
    """
    return (now - created_at) // timedelta(days=1) < retention_days


def _as_list(value: str | list[str] | None) -> list[str]:
    if value is None:
        return []
    return [value] if isinstance(value, str) else list(value)


def matches(binding: RetentionBinding, item: SweepItem, now: datetime) -> bool:
    """True when *item* satisfies every predicate of ``binding.match`` (ANDed)."""
    m = binding.match
    if m.asset is not None:
        patterns = _as_list(m.asset)
        if not any(
            fnmatch.fnmatchcase(aid, pat) for aid in item.asset_ids for pat in patterns
        ):
            return False
    if m.deployment_environment is not None:
        envs = _as_list(m.deployment_environment)
        if item.deployment_environment not in envs:
            return False
    if m.tag is not None:
        if not set(_as_list(m.tag)) <= item.tags:
            return False
    if m.age is not None:
        # `age` narrows which items the binding governs (min age); `window`
        # decides when a governed item is due.
        if now < compute_due_at(m.age, item.created_at):
            return False
    return True


def _resolve_action(
    due_bindings: list[RetentionBinding],
) -> tuple[RetentionBinding, RetentionAction] | None:
    """Resolve multi-binding conflicts (spec "Edge cases").

    Returns the (primary binding, action) pair, or ``None`` for a hard
    ``purge`` + ``crypto-shred`` conflict (``ambiguous_binding``). When
    several actions match, the least destructive still-satisfying action wins.
    """
    actions = {b.action for b in due_bindings}
    if RetentionAction.PURGE in actions and RetentionAction.CRYPTO_SHRED in actions:
        return None
    chosen = min(actions, key=lambda a: ACTION_SEVERITY[a])
    primary = next(b for b in due_bindings if b.action == chosen)
    return primary, chosen


def plan_sweep(
    items: list[SweepItem],
    bindings: list[RetentionBinding],
    holds: HoldContext,
    now: datetime | None = None,
    *,
    include_sealed: bool = False,
) -> list[PlannedDecision]:
    """Compute the sweep plan: one :class:`PlannedDecision` per actionable item.

    Items that match no binding, are not yet due, or are already in their
    terminal state (idempotency, ADR-0134 D2) produce no decision.

    A due item whose manifest ``run_id`` is not its directory name is refused
    (``identity_mismatch``) before any other check. A due purge of a NovaSeal-sealed
    capsule is skipped (``sealed_capsule``) unless *include_sealed*, the same
    refusal ``nova capsule delete`` makes.
    """
    now = now or datetime.now(tz=timezone.utc)
    decisions: list[PlannedDecision] = []
    enabled = [b for b in bindings if b.enabled]
    for item in items:
        matched = [b for b in enabled if matches(b, item, now)]
        due = [b for b in matched if now >= compute_due_at(b.window, item.created_at)]
        if not due:
            continue

        resolved = _resolve_action(due)
        matched_ids = [b.id for b in due]
        if resolved is None:
            first = due[0]
            decisions.append(
                PlannedDecision(
                    item=item,
                    binding_id=first.id,
                    matched_binding_ids=matched_ids,
                    action=first.action,
                    due_at=compute_due_at(first.window, item.created_at),
                    decision=Decision.ERROR,
                    reason="ambiguous_binding",
                    description=first.description,
                )
            )
            continue
        primary, action = resolved
        due_at = compute_due_at(primary.window, item.created_at)

        # Terminal-state no-op (D2): an already-expired item stays expired.
        if action is RetentionAction.EXPIRE_METADATA and item.expired:
            continue

        def _make(
            decision: Decision,
            reason: str | None = None,
            worm_locked_until: datetime | None = None,
            *,
            _item: SweepItem = item,
            _primary: RetentionBinding = primary,
            _action: RetentionAction = action,
            _due_at: datetime = due_at,
            _matched_ids: list[str] = matched_ids,
        ) -> PlannedDecision:
            return PlannedDecision(
                item=_item,
                binding_id=_primary.id,
                matched_binding_ids=_matched_ids,
                action=_action,
                due_at=_due_at,
                description=_primary.description,
                decision=decision,
                reason=reason,
                worm_locked_until=worm_locked_until,
            )

        # A capsule whose manifest names another run: the lock lookup and the
        # purge would not agree on which capsule this is. Never acted on.
        if item.identity_error is not None:
            decisions.append(_make(Decision.HELD, item.identity_error))
            continue

        # --- D4: holds always win, in fixed precedence -------------------
        # Any matched binding's hold, not only the primary's: otherwise the order
        # of the bindings, or a hold window that has not passed, decides it.
        if (
            holds.active_hold_ids
            or (action is not RetentionAction.EXPIRE_METADATA and holds.purge_hold_ids)
            or any(b.legal_hold and covers(b, item, now) for b in enabled)
        ):
            decisions.append(_make(Decision.HELD, "legal_hold_active"))
            continue
        locks = holds.worm_locks
        if action is RetentionAction.CRYPTO_SHRED:
            if holds.shred_worm_refusal is not None:
                decisions.append(_make(Decision.HELD, holds.shred_worm_refusal))
                continue
            if holds.shred_worm_locks is not None:
                locks = holds.shred_worm_locks
        lock = worm_hold(locks, item.item_id, item.path, now=now)
        if lock is not None:
            decisions.append(
                _make(Decision.HELD, lock.reason(item.item_id), lock.locked_until)
            )
            continue
        # The date on disk is not signed: the binding must be due by the signed one too.
        if item.signed_created_at is not None and item.signed_created_at > item.created_at:
            signed = item.model_copy(update={"created_at": item.signed_created_at})
            if not matches(primary, signed, now) or now < compute_due_at(
                primary.window, signed.created_at
            ):
                # Without a signed manifest there is no date to wait for: say what is missing.
                undigested = (
                    action is RetentionAction.PURGE
                    and include_sealed
                    and item.path is not None
                    and read_seal_root_digest(item.path) is None
                )
                decisions.append(
                    _make(Decision.HELD, NO_SEAL_DIGEST if undigested else SIGNED_WINDOW)
                )
                continue
        if action is RetentionAction.PURGE and holds.deletion_mode == "prohibited":
            decisions.append(_make(Decision.HELD, "deletion_prohibited"))
            continue
        if action is RetentionAction.PURGE and within_retention(
            item.created_at, holds.retention_days, now
        ):
            decisions.append(_make(Decision.HELD, "retention_window"))
            continue
        if action is RetentionAction.PURGE and item.sealed and not include_sealed:
            decisions.append(_make(Decision.HELD, SEALED_SKIPPED))
            continue

        decisions.append(_make(Decision.DUE))
    return decisions
