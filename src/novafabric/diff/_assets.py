"""What two runs recorded in ``assets.jsonl``, compared (experimental).

An asset is one that the run *recorded* (``record.asset`` or
``record_asset_consumption``), not one seen being read or used. A version is
compared by the number, and by the content hash where both sides hold one. The
label it went through is not compared: a label that moves between two runs that
used the same version changed nothing they used.
"""

from __future__ import annotations

from typing import Any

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
