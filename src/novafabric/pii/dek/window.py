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
"""The Art.17(3)(b) retention window of a data subject's key (experimental, ADR-0069).

The window keeps logs, so it runs from the newest capsule that uses the key, not from the
day the key was made: destroying the key removes the text of every one of them at once.
Three things date that use, and the newest decides:

- the capsules that carry the subject's PII, or may, at any depth of the capsule stores that
  are searched;
- the last time the key was given to a capture, which ``dek.db`` records, so a capsule
  written to another directory, or still being written, counts too;
- the day the key was made, which no use is older than.

In doubt the key is kept: a capsule that cannot be read or found, and a key from a release
that recorded no use and for which no capsule can be found, defer the erasure.
"""

from __future__ import annotations

import json
import os
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import cached_property
from pathlib import Path
from typing import TYPE_CHECKING

from novafabric import _paths
from novafabric._safe_path import in_store_tombstones
from novafabric.compliance._retention import retention_ends

if TYPE_CHECKING:
    from novafabric.retention.models import SweepItem
    from novafabric.retention.sweep import CapsuleInventory

_FOREVER = datetime.max.replace(tzinfo=timezone.utc)
#: How many of the things that cannot be established a reason names.
_NAMED = 5
REDACTION_MANIFEST = "redaction_manifest.json"


@dataclass(frozen=True)
class Declared:
    """A ``redaction_manifest.json``, at any depth of a capsule store."""

    path: Path
    #: Of the file and its folder, so that only one that changed is looked at again.
    mark: tuple[int, ...]
    #: The capsule of its folder, for a folder below those of the store, when it can be read.
    nested: SweepItem | None = None

    @cached_property
    def says(self) -> tuple[str, tuple[str, ...]]:
        """:func:`declaration`, or the folder's name and no reference when it says nothing.

        Read when asked for: of a capsule folder of a store only a renamed one needs it.
        """
        return declaration(self.path) or (self.path.parent.name, ())


@dataclass(frozen=True)
class Looked:
    """What the capsule stores held when they were read."""

    #: The stores that have to be there.
    required: tuple[Path, ...]
    inventories: dict[Path, CapsuleInventory]
    #: ``folder_marks`` of each store that was a directory, made before it was read.
    marks: dict[Path, dict[str, tuple[int, ...]]] = field(default_factory=dict)
    #: Every ``redaction_manifest.json`` of the stores, by its folder.
    declared: dict[Path, Declared] = field(default_factory=dict)
    #: The folders in the stores that cannot be listed.
    denied: tuple[Path, ...] = ()

    def covers(self, required: Sequence[Path], searched: Sequence[Path]) -> bool:
        """Whether this read serves an erasure that asks for these stores."""
        return set(required) <= set(self.required) and set(searched) <= set(self.inventories)


@dataclass(frozen=True)
class Deferral:
    """Why the key is kept for now, and until when at the least."""

    earliest_erasure_at: datetime
    reason: str


def stores_of(
    hold_roots: Iterable[Path], capsule_dirs: Iterable[Path] = ()
) -> tuple[list[Path], list[Path]]:
    """``(required, searched)`` capsule stores of an erasure.

    Searched: the stores a :class:`~novafabric.retention.holds.HoldLocations` in *hold_roots*
    was made for, *capsule_dirs* and the configured store. Required are the first two, and
    the configured store when ``NOVAFABRIC_CAPSULE_DIR`` names it or there is no other.
    """
    from novafabric.retention.holds import HoldLocations  # noqa: PLC0415 - imports pii.dek

    named = hold_roots.stores() if isinstance(hold_roots, HoldLocations) else []
    required = list(dict.fromkeys([*named, *capsule_dirs]))
    configured = _paths.default_capsule_dir()
    if os.environ.get("NOVAFABRIC_CAPSULE_DIR", "").strip() or not required:
        required = list(dict.fromkeys([*required, configured]))
    return required, list(dict.fromkeys([*required, configured]))


def redaction_manifests(store: Path, denied: list[Path] | None = None) -> list[Path]:
    """Every ``redaction_manifest.json`` at any depth of *store*, sorted.

    Links to folders are not followed, and the store's tombstone area is left out: what is
    there is being erased. A folder that cannot be listed is added to *denied*.
    """

    def refused(exc: OSError) -> None:
        gone = isinstance(exc, (FileNotFoundError, NotADirectoryError))
        if denied is not None and not gone:
            denied.append(Path(exc.filename))

    found = []
    top = os.fspath(store)
    for folder, folders, files in os.walk(top, onerror=refused):
        if os.path.dirname(folder) == top:  # the tombstone area is two folders down
            here = os.path.basename(folder)
            folders[:] = [n for n in folders if not in_store_tombstones(f"{here}/{n}")]
        if REDACTION_MANIFEST in files:
            found.append(Path(folder, REDACTION_MANIFEST))
    return sorted(found)


def declaration(manifest_path: Path) -> tuple[str, tuple[str, ...]] | None:
    """``(capsule id, subject references)`` of a ``redaction_manifest.json``.

    The id is its ``capsule_id``, else the name of its folder: a folder can be renamed.
    ``None`` when it cannot be read or does not have the shape. No link is followed.
    """
    from novafabric._capsule_fs import read_capsule_member_or_none  # noqa: PLC0415

    try:
        text = read_capsule_member_or_none(manifest_path, operation="nova pii erase")
        data = json.loads(text) if text else None
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
        return None
    refs = [e.get("subject_id_hmac") for e in data["entries"] if isinstance(e, dict)]
    return (
        str(data.get("capsule_id") or manifest_path.parent.name),
        tuple(dict.fromkeys(r for r in refs if isinstance(r, str) and r)),
    )


def _mark(manifest_path: Path) -> tuple[int, ...]:
    try:
        found = (manifest_path.parent.lstat(), manifest_path.lstat())
    except OSError:
        return ()  # read it again
    return tuple(
        n for s in found for n in (s.st_dev, s.st_ino, s.st_ctime_ns, s.st_mtime_ns, s.st_size)
    )


def _declarations(
    store: Path, denied: list[Path], known: dict[Path, Declared]
) -> dict[Path, Declared]:
    """The redaction manifests of *store*; *known* ones that did not change are kept."""
    from novafabric.retention.sweep import scan_capsules  # noqa: PLC0415

    found: dict[Path, Declared] = {}
    for manifest_path in redaction_manifests(store, denied):
        folder, mark = manifest_path.parent, _mark(manifest_path)
        before = known.get(folder)
        if before is not None and mark and before.mark == mark:
            found[folder] = before
            continue
        nested = None
        if folder != store and folder.parent != store:
            items = scan_capsules(folder.parent, only=[folder.name]).items
            nested = items[0] if items else None
        found[folder] = Declared(manifest_path, mark, nested)
    return found


def look(required: Sequence[Path], searched: Sequence[Path]) -> Looked:
    """Read the capsules of the *searched* stores."""
    from novafabric.retention.sweep import folder_marks, scan_capsules  # noqa: PLC0415

    inventories: dict[Path, CapsuleInventory] = {}
    marks: dict[Path, dict[str, tuple[int, ...]]] = {}
    for store in searched:
        if os.path.isdir(store):
            try:
                marks[store] = folder_marks(store)  # first: what changes from here on is seen
            except OSError:  # without marks every capsule is read again
                marks[store] = {}
        inventories[store] = scan_capsules(store)
    declared: dict[Path, Declared] = {}
    denied: list[Path] = []
    for store in searched:
        declared.update(_declarations(store, denied, {}))
    return Looked(tuple(required), inventories, marks, declared, tuple(denied))


def look_again(looked: Looked) -> Looked:
    """*looked* with the capsules that have arrived or changed since."""
    from novafabric.retention.sweep import (  # noqa: PLC0415
        CapsuleInventory,
        arrived_since,
        scan_capsules,
    )

    inventories: dict[Path, CapsuleInventory] = {}
    for store, before in looked.inventories.items():
        if store in looked.marks:
            new = arrived_since(store, looked.marks[store], before.items)
        else:
            new = scan_capsules(store)
        inventories[store] = CapsuleInventory(
            [*before.items, *new.items], [*before.unreadable, *new.unreadable]
        )
    declared = dict(looked.declared)  # what has gone meanwhile still counts
    denied: list[Path] = []
    for store in looked.inventories:
        declared.update(_declarations(store, denied, looked.declared))
    return Looked(looked.required, inventories, looked.marks, declared, tuple(denied))


def judge(
    subject_id: str,
    looked: Looked,
    *,
    months: int,
    now: datetime,
    key_made: datetime | None,
    last_used: datetime | None,
    last_use_unreadable: bool = False,
    capsule_ids: Collection[str] = (),
    known_subjects: Iterable[str] = (),
    pepper: bytes | None = None,
) -> Deferral | None:
    """Why the key of *subject_id* must be kept under a window of *months*; None if it need not.

    Args:
        looked: :func:`look` of the capsule stores.
        months: ``0`` means that no window applies.
        key_made: when the key was made.
        last_used: when a capture was last given the key; None when that is not on record.
        last_use_unreadable: there is such a record, and it cannot be read.
        capsule_ids: capsules that the caller says are the subject's; each has to be found.
        known_subjects: the subjects with a key, to tell their capsules from this one's.
        pepper: of the subject references; default ``NOVA_PII_PEPPER``.
    """
    if not months:
        return None
    from novafabric.retention.binding_holds import subject_matcher  # noqa: PLC0415
    from novafabric.retention.holds import unresolved_link_on_path  # noqa: PLC0415
    from novafabric.retention.models import SweepItem  # noqa: PLC0415

    pepper = pepper or os.environ.get("NOVA_PII_PEPPER", "").encode() or None
    may_carry = subject_matcher(subject_id, known_subjects=known_subjects, pepper=pepper)
    listed = set(capsule_ids)
    dated: list[tuple[datetime, str]] = []
    unknown: list[str] = []
    seen: set[str] = set()
    judged: set[Path] = set()  # the folders that an inventory answers for

    # A listed capsule that no folder is named after may be a renamed one.
    renamed = bool(
        listed
        - {item.item_id for i in looked.inventories.values() for item in i.items}
        - {u.path.name for i in looked.inventories.values() for u in i.unreadable}
    )

    def names(folder: Path) -> set[str]:
        """What a sweep and, after a rename, :func:`declaration` call the capsule there."""
        said = looked.declared.get(folder) if renamed else None
        return {folder.name} if said is None else {folder.name, said.says[0]}

    def date(item: SweepItem, called: str) -> None:
        if item.other_manifest_error is not None:
            unknown.append(f"a manifest of capsule {called} cannot be read")
        dates = [item.created_at, item.signed_created_at]
        if item.other_manifest is not None:
            dates.append(item.other_manifest.created_at)
        newest_of_item = max(_utc(d) for d in dates if d is not None)
        dated.append((newest_of_item, f"Capsule {called} was created at"))

    for store, inventory in looked.inventories.items():
        if unresolved_link_on_path(store) is not None:
            unknown.append(f"the capsule store {_shown(store)} cannot be reached")
        for broken in inventory.unreadable:
            judged.add(broken.path)
            if broken.path == store:
                unknown.append(f"the capsule store {_shown(store)} cannot be read")
            else:
                seen |= names(broken.path)
                unknown.append(
                    f"capsule {_shown(broken.path.name)} in {_shown(store)} cannot be read"
                )
        for item in inventory.items:
            known_as = {item.item_id}
            if item.path is not None:
                judged.add(item.path)
                known_as |= names(item.path)
            if listed & known_as or may_carry(item):
                seen |= known_as
                date(item, _shown(item.item_id))
    # Below the capsule folders of a store, and beside them.
    for folder, manifest in looked.declared.items():
        if folder in judged:
            continue
        known_as = {folder.name, manifest.says[0]} if listed else {folder.name}
        if manifest.nested is not None:
            if listed & known_as or may_carry(manifest.nested):
                seen |= known_as
                date(manifest.nested, _shown(folder))
        elif listed & known_as or (
            manifest.says[1]
            and may_carry(
                SweepItem(
                    item_id=folder.name, created_at=now, pii_subject_refs=list(manifest.says[1])
                )
            )
        ):
            seen |= known_as
            unknown.append(
                f"{_shown(folder)} has a redaction_manifest.json and no capsule manifest "
                "that can be read"
            )
    unknown.extend(
        f"the folder {_shown(folder)} cannot be listed"
        for folder in looked.denied
        if folder not in judged
    )
    unknown.extend(
        f"capsule {name} is not in a capsule store that was searched"
        for name in sorted(listed - seen)
    )
    if last_use_unreadable:
        unknown.append("the record of when the key was last used cannot be read")
    if last_used is not None:
        dated.append((_utc(last_used), "This subject's key was last used to encrypt at"))
    else:
        # A key of an earlier release: only the capsules that are found date its use.
        unknown.extend(
            f"the capsule store {_shown(store)} is not there"
            for store in looked.required
            if not os.path.isdir(store)
        )
        if not dated:
            unknown.append(
                "no capsule that uses the key was found (it may be stored elsewhere), and "
                "when the key was last used is not on record"
            )
        elif pepper is None:
            unknown.append(
                "NOVA_PII_PEPPER is not set, so this subject's capsules cannot be told from "
                "others"
            )
    if key_made is not None:
        dated.append((_utc(key_made), "This subject's key was made at"))

    newest, what = max(dated, key=lambda d: d[0]) if dated else (None, "")
    ends = None if newest is None else _ends(newest, months)
    if not unknown and (ends is None or now >= ends):
        return None
    window = (
        f"{months}-month Art.17(3)(b) retention window (EU AI Act log retention: Art.19(1) "
        "for providers, Art.26(6) for deployers)"
    )
    earliest = ends
    if unknown:
        unknown = list(dict.fromkeys(unknown))
        named = "; ".join(unknown[:_NAMED])
        if len(unknown) > _NAMED:
            named += f"; and {len(unknown) - _NAMED} more"
        earliest = max(_ends(now, months), ends or now)
        reason = (
            "The age of the data under this subject's key cannot be established, so it is "
            f"kept for the {window}: {named}. Repair what is named, or use a window of 0 "
            "months when none applies (--retention-months 0). Earliest erasure, at the "
            f"soonest: {earliest.isoformat()}."
        )
    else:
        assert newest is not None and earliest is not None
        ahead = " (a date in the future: check the clock)" if newest > now else ""
        reason = (
            f"{what} {newest.isoformat()}{ahead}, which is within the {window}. It is the "
            f"newest use of the key. Earliest erasure: {earliest.isoformat()}."
        )
    assert earliest is not None
    return Deferral(earliest, reason)


def _shown(path: Path | str) -> str:
    """*path* as text that can be written out: a name need not be UTF-8."""
    return str(path).encode("utf-8", "backslashreplace").decode("utf-8")


def _utc(value: datetime) -> datetime:
    """*value* as aware UTC; a naive one is taken to be UTC, as a capsule's date is."""
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    try:
        return value.astimezone(timezone.utc)
    except OverflowError:
        return _FOREVER


def _ends(start: datetime, months: int) -> datetime:
    try:
        return retention_ends(start, months)
    except (OverflowError, ValueError):  # past the last year a date can name
        return _FOREVER
