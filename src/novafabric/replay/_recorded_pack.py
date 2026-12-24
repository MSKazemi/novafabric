"""Which secret rules a capsule was recorded with, so that replay compares with the same.

Replay compares masked values and digests of masked values. A rule added since the capture
would mask a value on the replayed side that the capsule holds as it was, or holds a digest
of: an unchanged call would then not match, and two different values would read as equal.
The rules a newer pack added are therefore left out of such a comparison, and only there.

The version is what ``redaction-proof.json`` states. A wrong one cannot hide a difference:
fewer rules leave more of a value to compare, and an unknown version means every rule.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from novafabric.capture.secrets import pack_can_be_repeated, rules_newer_than

#: Extension the engine adds to its *queue copy* of a record (never the capsule): the
#: version of the pack, when it is older than the current one.
RECORDED_PACK_EXT = "io.novafabric.replay.recorded_pack"


#: The files whose records are compared.
_COMPARED = frozenset({"model-calls.jsonl", "tool-calls.jsonl"})


def recorded_pack(proof: Mapping[str, Any] | None) -> str | None:
    """The pack version to compare a capsule's records with; ``None`` for the current rules.

    ``None`` too when *proof* has a finding of a newer rule in those records: they were then
    redacted again since the capture. The records are not asked, because a prompt can hold
    the text of a marker.
    """
    packs = proof.get("packs") if proof is not None else None
    first = packs[0] if isinstance(packs, list) and packs else None
    version = first.get("version") if isinstance(first, dict) else None
    newer = rules_newer_than(version)
    if not newer and pack_can_be_repeated(version):
        return None
    findings = proof.get("findings") if proof is not None else None
    for finding in findings if isinstance(findings, list) else []:
        if (
            isinstance(finding, dict)
            and str(finding.get("rule_id")) in newer
            and str(finding.get("target_ref")) in _COMPARED
        ):
            return None
    return str(version)


def recorded_pack_of_text(proof: str | None) -> str | None:
    """:func:`recorded_pack` for the text of a proof; one that cannot be read states nothing."""
    try:
        parsed = json.loads(proof or "null")
    except (ValueError, RecursionError):
        return None
    return recorded_pack(parsed if isinstance(parsed, dict) else None)


def mark_recorded_pack(records: list[Any], pack: str | None) -> list[Any]:
    """Copies of *records* carrying :data:`RECORDED_PACK_EXT`; the same list without *pack*."""
    if pack is None:
        return records
    out = []
    for record in records:
        if isinstance(record, dict):
            ext = record.get("extensions")
            ext = dict(ext) if isinstance(ext, dict) else {}
            record = {**record, "extensions": {**ext, RECORDED_PACK_EXT: pack}}
        out.append(record)
    return out


def pack_of(record: Mapping[str, Any]) -> str | None:
    """The pack version *record* was marked with, or ``None`` for the current rules."""
    ext = record.get("extensions")
    pack = ext.get(RECORDED_PACK_EXT) if isinstance(ext, dict) else None
    return pack if isinstance(pack, str) else None


def cannot_be_repeated(pack: str | None) -> str | None:
    """Why a digest taken under *pack* may differ for an equal value, or ``None``."""
    if pack is None or pack_can_be_repeated(pack):
        return None
    return (
        "the capsule keeps only a digest, taken after its secrets were masked with an older "
        f"rule pack ({pack}) that this release cannot repeat exactly"
    )
