"""Tell a capsule whose capture stopped part way from a finished one.

``nova capture`` writes ``capsule.yaml`` once before finalization (lineage, the C2PA
marker and the OTel spans read it) and replaces it with the final manifest at the
end. The first write carries ``metadata.capture_incomplete``
(:data:`CAPTURE_INCOMPLETE_KEY`); only the final manifest drops it. So a capture
stopped in between -- its process killed, or a write that failed with the disk
full -- leaves either no ``capsule.yaml`` at all (it stopped before the manifest)
or one that still carries the key.

This module is the one definition every reader uses (``nova validate``,
``nova verify``, ``nova replay``, ``nova diff``, ``nova serve``'s run list and run
detail). It has no heavy imports, and every function here never raises.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Literal

#: The ``metadata`` key ``capsule.yaml`` carries until finalization writes the
#: final manifest. ``metadata`` values are free-form strings in the run-capsule
#: schema, so the key is no format change.
CAPTURE_INCOMPLETE_KEY = "capture_incomplete"
CAPTURE_INCOMPLETE_NOTE = (
    "capsule finalization had not completed when this manifest was written; "
    "a capsule whose capture finished never carries this key"
)

#: The streams ``nova capture`` creates in a capsule before the workload starts
#: (``CapsuleWriter.open``). A directory holding one of them but no
#: ``capsule.yaml`` is a capsule whose capture never reached its manifest.
CAPSULE_STREAM_FILES: tuple[str, ...] = (
    "trace.jsonl",
    "model-calls.jsonl",
    "tool-calls.jsonl",
    "assets.jsonl",
)

#: Why a capsule is incomplete: ``"no-manifest"`` (streams but no ``capsule.yaml``)
#: or ``"marker"`` (``capsule.yaml`` still carries the key).
IncompleteKind = Literal["no-manifest", "marker"]

#: Largest ``capsule.yaml`` searched for the marker. A marked manifest is the
#: pre-digest one (no ``evidence_digests`` map), so it is small; a larger file is a
#: finalized manifest and is not read at all.
_MAX_MANIFEST_BYTES = 4 * 1024 * 1024

#: The marker as ``yaml.dump`` writes it: a two-space key under ``metadata:``. A
#: cheap byte pre-filter so a list of finished capsules is never YAML-parsed for it.
_MARKER_BYTES = f"\n  {CAPTURE_INCOMPLETE_KEY}:".encode()


def capture_incomplete_note(manifest: Any) -> str | None:
    """``metadata.capture_incomplete`` of *manifest*, or None for a finished capsule."""
    metadata = manifest.get("metadata") if isinstance(manifest, dict) else None
    value = metadata.get(CAPTURE_INCOMPLETE_KEY) if isinstance(metadata, dict) else None
    return str(value) if value else None


def capsule_streams_present(capsule_dir: Path) -> bool:
    """True when *capsule_dir* holds any capsule stream (a link counts; never followed)."""
    return any(os.path.lexists(capsule_dir / name) for name in CAPSULE_STREAM_FILES)


def manifest_marks_incomplete(capsule_dir: Path, *, prefilter: bool = False) -> bool:
    """True when ``capsule.yaml`` in *capsule_dir* carries the in-progress marker.

    The file is opened without following a link and bounded in size; a missing,
    linked, special or malformed manifest answers False (other checks report it).
    *prefilter* skips the YAML parse unless the marker appears as ``yaml.dump``
    writes it -- for a run list that checks many capsules; a single-capsule
    command parses every time, so a hand-reformatted manifest is still caught.
    """
    from novafabric._capsule_fs import CapsuleEntryError, read_capsule_file  # noqa: PLC0415

    try:
        raw = read_capsule_file(
            capsule_dir, "capsule.yaml", operation="incomplete-capsule check",
            max_bytes=_MAX_MANIFEST_BYTES,
        )
    except (OSError, CapsuleEntryError, ValueError):
        return False
    if prefilter and _MARKER_BYTES not in raw:
        return False
    try:
        import yaml  # noqa: PLC0415

        return capture_incomplete_note(yaml.safe_load(raw.decode("utf-8", "replace"))) is not None
    except Exception:  # noqa: BLE001 -- a malformed manifest is not this check's to report
        return False


def incomplete_capsule_kind(capsule_dir: Path) -> IncompleteKind | None:
    """Why *capsule_dir* is an incomplete capsule, or None when nothing says it is."""
    try:
        if not os.path.lexists(capsule_dir / "capsule.yaml"):
            return "no-manifest" if capsule_streams_present(capsule_dir) else None
    except (OSError, ValueError):
        return None
    return "marker" if manifest_marks_incomplete(capsule_dir) else None


def incomplete_capsule_message(kind: IncompleteKind) -> str:
    """The one-line explanation every command prints for *kind*."""
    if kind == "no-manifest":
        return (
            "incomplete capsule: no capsule.yaml — the capture stopped before it "
            "wrote the manifest (its process was killed, or a write failed)"
        )
    return (
        "incomplete capsule: the capture did not finish writing it "
        "(metadata.capture_incomplete) — it stopped before the final manifest was "
        "written (its process was killed, or a write failed, e.g. with the disk full)"
    )


def incomplete_capsule_warning(capsule_dir: Path, command: str) -> str | None:
    """A one-line warning for a command that reads *capsule_dir*, or None.

    ``nova replay`` and ``nova diff`` still run on an incomplete capsule (what
    was recorded may be all there is), but their result rests on incomplete
    evidence, so they say so first.
    """
    kind = incomplete_capsule_kind(capsule_dir)
    if kind is None:
        return None
    return (
        f"warning: {capsule_dir}: {incomplete_capsule_message(kind)}; "
        f"{command} reads what was recorded, which may be incomplete"
    )
