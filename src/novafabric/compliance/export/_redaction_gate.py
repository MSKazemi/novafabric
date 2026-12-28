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
"""The redaction gate of every export that copies capsule files (THREAT_MODEL I-11).

Exporting distributes the capsule's bytes, so a capsule whose redaction is skipped or
unproven does not leave unless the operator says so (``--allow-unsafe-skips``). The
Evidence Bundle has its own, stricter gate (:mod:`novafabric.evidence.bundle`); every
other export calls :func:`refuse_unredacted`, so they cannot drift apart.

The seal is checked first and separately (:mod:`._seal_guard`): no flag waives that.
"""

from __future__ import annotations

import json
from pathlib import Path

from novafabric._capsule_fs import read_required_capsule_member


class UnsafeSkipsExportError(RuntimeError):
    """A capsule's redaction proof records unsafe_skips (export refused)."""

    #: Directory name of the refused capsule, as :func:`refuse_unredacted` sets it.
    capsule_name: str | None = None


class RedactionProofError(UnsafeSkipsExportError):
    """A capsule has no usable redaction proof, so its redaction is unproven."""


def count_unsafe_skips(capsule_dir: Path, *, operation: str = "export-blob") -> int:
    """Count ``unsafe_skips`` entries in the capsule's redaction proof.

    Fails closed, as the ``nova export-evidence`` gate does (review
    storage-backup-05): an absent proof (redaction never ran), one that is not
    valid JSON (a torn write), not an object, or whose ``unsafe_skips`` is not a
    list raises :class:`RedactionProofError` — it used to read as "0 unsafe
    skips" (or crash), so an incompletely redacted capsule left quietly.

    Raises:
        RedactionProofError: no usable redaction proof.
        CapsuleRequiredFileError: the proof is a link, FIFO or directory.
    """
    name = capsule_dir.name
    text = read_required_capsule_member(
        capsule_dir / "redaction-proof.json", operation=operation
    )
    if text is None:
        raise RedactionProofError(
            f"capsule {name} has no redaction-proof.json: its redaction never ran"
        )
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        raise RedactionProofError(
            f"capsule {name}: redaction-proof.json is not valid JSON (a torn write?)"
        ) from None
    if not isinstance(data, dict):
        raise RedactionProofError(f"capsule {name}: redaction-proof.json is not a JSON object")
    from novafabric.trust.novaseal.capsule_verify import (  # noqa: PLC0415
        redaction_proof_not_covered,
    )

    if redaction_proof_not_covered(capsule_dir):
        raise RedactionProofError(
            f"capsule {name}: the seal does not cover redaction-proof.json, so it is not evidence"
        )
    skips = data.get("unsafe_skips") or []
    if not isinstance(skips, list):
        raise RedactionProofError(
            f"capsule {name}: redaction-proof.json's unsafe_skips is not a list"
        )
    return len(skips)


def refuse_unredacted(
    capsule_dir: Path, *, allow_unsafe_skips: bool, operation: str = "export-blob"
) -> None:
    """Refuse to export a capsule whose redaction is skipped or unproven.

    Args:
        allow_unsafe_skips: the operator's ``--allow-unsafe-skips``; nothing is refused.
        operation: the export, as an unreadable proof names it.

    Raises:
        RedactionProofError: no usable redaction proof.
        UnsafeSkipsExportError: the proof records ``unsafe_skips``.
        CapsuleRequiredFileError: the proof is a link, FIFO or directory.
    """
    try:
        skips = count_unsafe_skips(capsule_dir, operation=operation)
    except RedactionProofError as exc:
        if not allow_unsafe_skips:
            unproven = RedactionProofError(f"{exc}; pass --allow-unsafe-skips to export anyway")
            unproven.capsule_name = capsule_dir.name
            raise unproven from None
        return
    if skips and not allow_unsafe_skips:
        refusal = UnsafeSkipsExportError(
            f"capsule {capsule_dir.name} has {skips} unsafe_skips entries in "
            "redaction-proof.json; pass --allow-unsafe-skips to export anyway"
        )
        refusal.capsule_name = capsule_dir.name
        raise refusal
