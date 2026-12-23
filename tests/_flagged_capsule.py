"""Capsules whose manifest carries a trust flag, sealed or not."""

from __future__ import annotations

from pathlib import Path

from assurance_challenge import corpus

INCOMPLETE = {"capture_incomplete": "stopped before the final manifest"}
TAMPERED = {"capture_tampered": "a link was planted in outputs"}


def flagged_capsule(path: Path, metadata: dict[str, str], *, sealed: bool) -> Path:
    """A capsule with *metadata* in its manifest; *sealed* needs ``seal_home`` first."""
    written = corpus.write(path, corpus.files(), corpus.manifest(metadata=metadata))
    if sealed:
        corpus.seal(path, written)
    return path
