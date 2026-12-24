"""What two runs recorded in ``assets.jsonl``, compared (experimental).

An asset is one that the run *recorded* (``record.asset`` or
``record_asset_consumption``), not one seen being read or used. A version is
compared by the number, and by the content hash where both sides hold one. The
label it went through is not compared: a label that moves between two runs that
used the same version changed nothing they used.

The files ``record.skill`` read are compared on their own, for information: the registry
version says what the file should be, its digest says what it was.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from novafabric._hashutil import is_canonical_digest

_UNKNOWN = "unknown"

#: (asset_type or "", asset_name) -> version -> content hashes recorded for it
_Recorded = dict[tuple[str, str], dict[str, set[str]]]


def _identity(record: dict[str, Any]) -> tuple[str, str, str, str | None] | None:
    """``(type, name, version, content_hash)`` of one record, or None if it names no asset."""
    resolution = record.get("resolution")
    if isinstance(resolution, dict):
        kind, name = resolution.get("asset_type"), resolution.get("asset_name")
        version = resolution.get("resolved_version")
        digest = resolution.get("resolved_content_hash")
        if isinstance(kind, str) and isinstance(name, str) and name and isinstance(version, str):
            return kind, name, version, digest if isinstance(digest, str) else None
        return None
    ref = record.get("asset_ref")
    if isinstance(ref, str) and ref:
        name, _, version = ref.rpartition("@")
        return ("", name, version, None) if name else ("", ref, _UNKNOWN, None)
    requested = record.get("requested_ref")
    if isinstance(requested, str) and requested:
        kind, colon, rest = requested.partition(":")
        if not colon:
            kind, rest = "", requested
        name = rest.rpartition("@")[0] or rest
        return (kind, name, _UNKNOWN, None) if name else None
    return None


def _recorded(records: list[dict[str, Any]]) -> tuple[_Recorded, int]:
    """The assets one run recorded, and how many records named none."""
    out: _Recorded = {}
    unreadable = 0
    for record in records:
        identity = _identity(record)
        if identity is None:
            unreadable += 1
            continue
        kind, name, version, digest = identity
        hashes = out.setdefault((kind, name), {}).setdefault(version, set())
        if digest:
            hashes.add(digest)
    return out, unreadable


def _listed(versions: dict[str, set[str]]) -> list[dict[str, Any]]:
    return [
        {"version": version, "content_hashes": sorted(versions[version])}
        for version in sorted(versions)
    ]


def compare_assets(
    records_a: list[dict[str, Any]], records_b: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], list[str], tuple[int, int]]:
    """``(changes, not_comparable, unreadable record counts per side)``.

    An asset recorded on both sides with an unresolved version on either is
    *not comparable*: two ``unknown`` values are not the same version.
    """
    a, unreadable_a = _recorded(records_a)
    b, unreadable_b = _recorded(records_b)
    changes: list[dict[str, Any]] = []
    not_comparable: list[str] = []
    for key in sorted(a.keys() | b.keys()):
        kind, name = key
        before, after = a.get(key), b.get(key)
        if before is None or after is None:
            change = "added" if before is None else "removed"
        elif _UNKNOWN in before or _UNKNOWN in after:
            not_comparable.append(f"{kind}:{name}" if kind else name)
            continue
        elif before.keys() != after.keys() or any(
            before[v] and after[v] and before[v] != after[v] for v in before
        ):
            change = "changed"
        else:
            continue
        changes.append({
            "asset_type": kind or None,
            "asset_name": name,
            "change": change,
            "before": _listed(before or {}),
            "after": _listed(after or {}),
        })
    return changes, not_comparable, (unreadable_a, unreadable_b)


@dataclass
class _SkillFile:
    digests: set[str] = field(default_factory=set)
    #: What ``record.skill`` said of the file against the registry.
    statuses: set[str] = field(default_factory=set)
    #: Checks that hold no digest: the file was missing or could not be read.
    unknown_checks: int = 0


def _skill_files(records: Sequence[dict[str, Any]]) -> dict[tuple[str, str], _SkillFile]:
    """The skill files one run checked, by asset; an asset without a check is not listed."""
    out: dict[tuple[str, str], _SkillFile] = {}
    for record in records:
        identity = _identity(record)
        if identity is None or "skill_check" not in record:
            continue
        found = out.setdefault(identity[:2], _SkillFile())
        check = record["skill_check"]
        status = check.get("status") if isinstance(check, dict) else None
        digest = check.get("file_sha256") if isinstance(check, dict) else None
        found.statuses.add(status if isinstance(status, str) and status else _UNKNOWN)
        if isinstance(digest, str) and is_canonical_digest(digest):
            found.digests.add(digest)
        else:
            found.unknown_checks += 1
    return out


def compare_skill_files(
    records_a: Sequence[dict[str, Any]], records_b: Sequence[dict[str, Any]]
) -> dict[str, list[dict[str, Any]]]:
    """``{"changed", "same", "not_known"}``: the skill files of assets both runs recorded.

    Empty when neither run checked a file of an asset they share. The digests are of the
    raw bytes, so line endings alone make a file *changed* while both runs say ``match``.
    A run with no digest for the file, or that recorded the asset without checking a file,
    leaves it *not known*: two missing files are not the same file.
    """
    a, b = _skill_files(records_a), _skill_files(records_b)
    shared = _recorded(list(records_a))[0].keys() & _recorded(list(records_b))[0].keys()
    out: dict[str, list[dict[str, Any]]] = {"changed": [], "same": [], "not_known": []}
    for key in sorted(shared & (a.keys() | b.keys())):
        before, after = a.get(key, _SkillFile()), b.get(key, _SkillFile())
        entry: dict[str, Any] = {"asset_type": key[0] or None, "asset_name": key[1]}
        if before.digests and after.digests:
            entry["before"] = sorted(before.digests)
            entry["after"] = sorted(after.digests)
            kind = "same" if before.digests == after.digests else "changed"
        else:
            kind = "not_known"
        entry["statuses"] = {"a": sorted(before.statuses), "b": sorted(after.statuses)}
        entry["unknown_checks"] = {"a": before.unknown_checks, "b": after.unknown_checks}
        out[kind].append(entry)
    return out if any(out.values()) else {}
