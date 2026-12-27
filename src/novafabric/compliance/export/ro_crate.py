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
"""RO-Crate v1.1 export for NovaFabric Run Capsules.

Produces a compliant RO-Crate v1.1 ZIP archive containing:
  - ro-crate-metadata.json  (JSON-LD, conformsTo 1.1)
  - Capsule files copied from the source capsule directory

Spec: https://www.researchobject.org/ro-crate/specification/1.1/
No external RO-Crate SDK is required — JSON-LD is hand-crafted.
"""

from __future__ import annotations

import functools
import json
import zipfile
from collections.abc import Callable, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from novafabric import _capsule_fs
from novafabric._capsule_fs import read_capsule_file, read_required_capsule_member
from novafabric.compliance.export._left_out import SEAL_ENVELOPE, is_hidden, left_out_lines
from novafabric.compliance.export._redaction_gate import refuse_unredacted
from novafabric.compliance.export._seal_guard import (
    ExcludedFile,
    files_outside_seal,
    sealed_view,
)
from novafabric.registry.runs_cache import run_id_of

_OPERATION = "an RO-Crate export"

#: The crate's own metadata member (RO-Crate 1.1 §"RO-Crate Metadata File").
_METADATA_NAME = "ro-crate-metadata.json"

#: Root names a reader may take as the crate metadata: the 1.1 name and the 1.0
#: legacy ``.jsonld`` name that RO-Crate 1.1 readers still accept.
_RESERVED_ROOT_NAMES = frozenset({_METADATA_NAME, "ro-crate-metadata.jsonld"})


def _is_reserved_root_name(rel: str) -> bool:
    """True when *rel*, extracted, can land on a crate metadata name.

    Compared case-insensitively (macOS and Windows file systems fold case, so
    ``RO-Crate-Metadata.json`` extracted after the real member overwrites it)
    and without trailing dots and spaces (Windows strips them on extraction,
    and so does Python's ``zipfile`` there).
    """
    return "/" not in rel and rel.rstrip(". ").casefold() in _RESERVED_ROOT_NAMES


def is_crate_file(rel: str) -> bool:
    """True when the crate packs capsule file *rel*: top level, ``.seal/`` or ``seal/``."""
    return "/" not in rel or (rel.count("/") == 1 and rel.split("/")[0] in (".seal", "seal"))


class RoCrateReservedNameError(_capsule_fs.CapsuleEntryError):
    """The capsule holds a top-level file named like the crate's own metadata.

    Copied into the archive, it was a second ``ro-crate-metadata.json`` member, and a
    ZIP reader takes the last member of a name: the capsule's file replaced the
    metadata NovaFabric wrote. No archive is written.
    """

# Well-known capsule file names that become File entities in the crate graph.
_CAPSULE_FILES = [
    "model-calls.jsonl",
    "lineage.jsonl",
    "evidence.json",
    "tool-calls.jsonl",
    "trace.jsonl",
    "assets.jsonl",
    "capsule.yaml",
    "redaction-proof.json",
]

# MIME type mapping for known extensions
_MIME_TYPES: dict[str, str] = {
    ".jsonl": "application/x-ndjson",
    ".json": "application/json",
    ".yaml": "application/yaml",
    ".yml": "application/yaml",
    ".tsr": "application/octet-stream",
    ".dsse": "application/json",
    ".zip": "application/zip",
}

_RO_CRATE_CONTEXT = "https://w3id.org/ro/crate/1.1/context"
_RO_CRATE_SPEC = "https://w3id.org/ro/crate/1.1"


def _mime_type(filename: str) -> str:
    suffix = Path(filename).suffix.lower()
    return _MIME_TYPES.get(suffix, "application/octet-stream")


def _build_metadata(
    capsule_dir: Path,
    file_entities: list[dict[str, Any]],
    run_id: str,
) -> dict[str, Any]:
    """Build the ro-crate-metadata.json JSON-LD document."""
    now = datetime.now(timezone.utc).isoformat()

    # Root dataset entity (the capsule itself)
    root_dataset: dict[str, Any] = {
        "@id": "./",
        "@type": "Dataset",
        "name": f"NovaFabric Run Capsule {run_id}",
        "description": (
            f"Run capsule {run_id} exported from NovaFabric. "
            "Contains the files of one captured AI agent run."
        ),
        "datePublished": now,
        "conformsTo": {"@id": _RO_CRATE_SPEC},
        "hasPart": [{"@id": f["@id"]} for f in file_entities],
        "identifier": run_id,
        "creator": {
            "@type": "SoftwareApplication",
            "name": "NovaFabric",
            "url": "https://github.com/MSKazemi/novafabric",
        },
    }

    # Metadata file descriptor (required by spec)
    metadata_descriptor: dict[str, Any] = {
        "@id": "ro-crate-metadata.json",
        "@type": "CreativeWork",
        "about": {"@id": "./"},
        "conformsTo": {"@id": _RO_CRATE_SPEC},
        "dateCreated": now,
    }

    graph: list[dict[str, Any]] = [metadata_descriptor, root_dataset] + file_entities

    return {
        "@context": _RO_CRATE_CONTEXT,
        "@graph": graph,
    }


def export_ro_crate(
    capsule_dir: Path,
    output_path: Path,
    *,
    shown_manifest: Callable[[str], str] | None = None,
    leave_out_hidden: bool = False,
    allow_unsafe_skips: bool = False,
) -> Path:
    """Export a Run Capsule as an RO-Crate v1.1 ZIP archive.

    Args:
        capsule_dir: Path to the source capsule directory.  Must exist.
        output_path: Destination ``.zip`` file path.  Parent directories
            are created automatically.
        shown_manifest: Given the text of ``capsule.yaml``, returns the text to pack,
            for a caller who may not see all of it. The capsule is not changed. Where
            it changes the text, the seal envelope, which holds the manifest, is left out.
        leave_out_hidden: Pack and name no file hidden by its name (``.seal/`` stays).
        allow_unsafe_skips: Export although the redaction is skipped or unproven.

    What is left out for the caller is said in the root entity, ``novafabric:leftOut``.

    Returns:
        ``output_path`` (the written ZIP file).

    Raises:
        FileNotFoundError: If ``capsule_dir`` does not exist.
        CapsuleLinkError: The capsule holds a symbolic link, including one
            planted during the export. No archive is written.
        RoCrateReservedNameError: The capsule holds a top-level
            ``ro-crate-metadata.json``. No archive is written.
        CapsuleSealInvalidError: a sealed file was edited after sealing.
        UnsafeSkipsExportError: ``redaction-proof.json`` records ``unsafe_skips``
            or is not usable, and *allow_unsafe_skips* is not set.
    """
    # On the capsule itself, not the view, which lacks an uncovered proof.
    refuse = functools.partial(
        refuse_unredacted,
        capsule_dir,
        allow_unsafe_skips=allow_unsafe_skips,
        operation=_OPERATION,
    )
    # Files the seal does not cover are listed in the metadata, never packed.
    with sealed_view(capsule_dir) as view:
        return _write_crate(
            view,
            output_path,
            files_outside_seal(capsule_dir),
            shown_manifest,
            leave_out_hidden,
            refuse,
        )


def _write_crate(
    capsule_dir: Path,
    output_path: Path,
    outside: Sequence[ExcludedFile],
    shown_manifest: Callable[[str], str] | None,
    leave_out_hidden: bool,
    refuse: Callable[[], None],
) -> Path:
    from novafabric.capsule._manifest_write import check_export_target  # noqa: PLC0415

    check_export_target(output_path)
    if not capsule_dir.exists():
        raise FileNotFoundError(
            f"Capsule directory not found: {capsule_dir}"
        )
    if not capsule_dir.is_dir():
        raise NotADirectoryError(
            f"Expected a directory, got: {capsule_dir}"
        )

    # Resolve run_id from the manifest, falling back to the directory name.
    #
    # This used to read `capsule_dir.name` alone. On a freshly captured capsule the
    # directory IS the run id, so the result was correct -- by coincidence. It stops
    # being correct the moment the directory is renamed, copied under another name,
    # or extracted from an archive, and `identifier` is precisely the RO-Crate field
    # that is supposed to survive relocation. Found by the F10 fidelity check, which
    # compares the exported document against the capsule's own manifest rather than
    # against a list of required keys (ADR-0256).
    run_id = capsule_dir.name
    # Present but unusable (a link, FIFO, directory): CapsuleRequiredFileError,
    # never a crate that silently lacks its manifest. Unparseable YAML is still
    # tolerated below.
    capsule_text = read_required_capsule_member(
        capsule_dir / "capsule.yaml", operation="compliance export"
    )
    if capsule_text is not None:
        try:

            from novafabric import _bounded_yaml  # noqa: PLC0415

            manifest = _bounded_yaml.safe_load(capsule_text) or {}
            if isinstance(manifest, dict) and manifest.get("run_id"):
                run_id = run_id_of(manifest, capsule_dir.name)
        except _bounded_yaml.YamlLimitError:
            raise
        except Exception:  # noqa: BLE001 - a damaged manifest must not fail the export
            pass

    # Never follow a link: a planted ``notes.txt -> ~/.ssh/id_rsa`` used to be
    # zipped as a capsule file. Any link in the capsule refuses the export.
    listing = _capsule_fs.list_capsule(capsule_dir, operation=_OPERATION)

    # Top-level files plus the .seal/ (or seal/) subdirectory, as before.
    selected = [rel for rel in listing.files if is_crate_file(rel)]
    reserved = sorted(rel for rel in selected if _is_reserved_root_name(rel))
    if reserved:
        # The directory name only: the API returns this message (HTTP 422), and
        # the server's absolute capsule path is not the caller's to see.
        raise RoCrateReservedNameError(
            f"capsule {capsule_dir.name} holds {', '.join(repr(r) for r in reserved)}, "
            f"which can stand for the crate's own {_METADATA_NAME}; refusing to export "
            "(it would replace the metadata in the archive or once extracted)"
        )
    hidden = 0
    if leave_out_hidden:
        hidden = sum(map(is_hidden, [*selected, *(f.path for f in outside)]))
        selected = [rel for rel in selected if not is_hidden(rel)]
        outside = [f for f in outside if not is_hidden(f.path)]
    payloads: dict[str, bytes] = {
        rel: read_capsule_file(listing.root, rel, operation=_OPERATION) for rel in selected
    }
    masked = envelope = False
    if shown_manifest is not None and "capsule.yaml" in payloads:
        text = payloads["capsule.yaml"].decode("utf-8", errors="surrogateescape")
        shown = shown_manifest(text)
        masked = shown != text
        payloads["capsule.yaml"] = shown.encode("utf-8", errors="surrogateescape")
        if masked:
            envelope = payloads.pop(SEAL_ENVELOPE, None) is not None
    file_entities: list[dict[str, Any]] = [
        {
            "@id": rel,
            "@type": "File",
            "name": rel.rsplit("/", 1)[-1],
            "encodingFormat": _mime_type(rel),
            "contentSize": len(data),
        }
        for rel, data in payloads.items()
    ]

    # Build metadata
    metadata = _build_metadata(capsule_dir, file_entities, run_id)
    root = next(e for e in metadata["@graph"] if e["@id"] == "./")
    if outside:
        root["novafabric:notCoveredBySeal"] = [f.as_record() for f in outside]
    lines = left_out_lines(hidden, manifest_masked=masked, envelope=envelope)
    if lines:
        root["novafabric:leftOut"] = ["This crate is not complete.", *lines]
    metadata_bytes = json.dumps(metadata, indent=2, ensure_ascii=False).encode("utf-8")

    refuse()

    # Write ZIP
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output_path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(_METADATA_NAME, metadata_bytes)
        for rel, data in payloads.items():
            zf.writestr(rel, data)

    return output_path
