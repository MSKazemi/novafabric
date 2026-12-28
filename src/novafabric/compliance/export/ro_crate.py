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

Produces an RO-Crate v1.1 ZIP archive containing:
  - ro-crate-metadata.json  (JSON-LD, conformsTo 1.1)
  - every regular file of the source capsule directory, subfolders included

A file the seal does not cover, a file that is not a regular file and a file whose
name cannot be an archive member are left out, and the root entity names them. The
crate carries no checksums and no signature of its own.

Spec: https://www.researchobject.org/ro-crate/specification/1.1/
No external RO-Crate SDK is required — JSON-LD is hand-crafted.
"""

from __future__ import annotations

import functools
import json
import time
import zipfile
from collections.abc import Callable, Iterator, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

from novafabric import _capsule_fs
from novafabric._capsule_fs import read_capsule_file, read_required_capsule_member
from novafabric._safe_path import publishing_file
from novafabric.compliance.export._left_out import (
    SEAL_ENVELOPE,
    is_hidden,
    left_out_lines,
    printable_name,
    unsafe_name_reason,
)
from novafabric.compliance.export._redaction_gate import refuse_unredacted
from novafabric.compliance.export._seal_guard import (
    ExcludedFile,
    add_export_note,
    files_outside_seal,
    sealed_view,
)
from novafabric.registry.runs_cache import run_id_of

_OPERATION = "an RO-Crate export"
_CHUNK = 1 << 20

#: Characters an ``@id`` keeps: RO-Crate 1.1 wants a URI path, so a space, ``%``, ``#``
#: and the like are percent-encoded. Printable non-ASCII stays, as an IRI.
_ID_SAFE = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~/!$&'()*+,;=@"
)

#: The crate's own metadata member (RO-Crate 1.1 §"RO-Crate Metadata File").
_METADATA_NAME = "ro-crate-metadata.json"

#: Root names a reader may take as the crate metadata: the 1.1 name and the 1.0
#: legacy ``.jsonld`` name that RO-Crate 1.1 readers still accept.
_RESERVED_ROOT_NAMES = frozenset({_METADATA_NAME, "ro-crate-metadata.jsonld"})


def _is_reserved_root_name(rel: str) -> bool:
    """True when *rel*, or its top folder, can land on a crate metadata name once extracted.

    Compared case-insensitively (macOS and Windows file systems fold case, so
    ``RO-Crate-Metadata.json`` extracted after the real member overwrites it)
    and without trailing dots and spaces (Windows strips them on extraction,
    and so does Python's ``zipfile`` there).
    """
    top = rel.replace("\\", "/").split("/", 1)[0]
    return top.rstrip(". ").casefold() in _RESERVED_ROOT_NAMES


class RoCrateTooLargeError(Exception):
    """The files the crate would pack are over the caller's byte limit."""

    def __init__(self, limit: int) -> None:
        super().__init__(f"the files of this RO-Crate are over {limit} bytes")
        self.limit = limit


class RoCrateReservedNameError(_capsule_fs.CapsuleEntryError):
    """The capsule holds a top-level entry named like the crate's own metadata.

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
    ".csv": "text/csv",
    ".log": "text/plain",
    ".md": "text/markdown",
    ".txt": "text/plain",
}

_RO_CRATE_CONTEXT = "https://w3id.org/ro/crate/1.1/context"
_RO_CRATE_SPEC = "https://w3id.org/ro/crate/1.1"


def _mime_type(filename: str) -> str:
    suffix = Path(filename).suffix.lower()
    return _MIME_TYPES.get(suffix, "application/octet-stream")


def _entity_id(rel: str) -> str:
    """The ``@id`` of the File entity for archive member *rel*."""
    return "".join(
        c if c in _ID_SAFE or (not c.isascii() and c.isprintable()) else quote(c, safe="")
        for c in rel
    )


def _build_metadata(
    file_entities: list[dict[str, Any]],
    run_id: str,
    *,
    complete: bool,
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
            + (
                "Contains every regular file of the capsule of one captured AI agent run."
                if complete
                else "Does not contain every file of the capsule of one captured AI agent "
                "run; novafabric:leftOut and novafabric:notCoveredBySeal say what is left out."
            )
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
    max_bytes: int | None = None,
    chosen: bool = True,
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
        max_bytes: Most bytes of capsule files to pack; None for no limit.
        chosen: ``False`` for a default *output_path*: nothing is written through a
            link or a hard link there.

    Every regular file of the capsule is packed, as it is: the export redacts nothing.
    What is left out is said in the root entity (``novafabric:leftOut``, and
    ``novafabric:notCoveredBySeal`` for files added after sealing). Files are
    streamed, never held whole in memory. The archive is built in a temporary file and
    then written into *output_path* (:func:`~novafabric._safe_path.publishing_file`), so
    a failed export leaves the earlier archive as it was.

    Returns:
        ``output_path`` (the written ZIP file).

    Raises:
        FileNotFoundError: If ``capsule_dir`` does not exist.
        CapsuleLinkError: The capsule holds a symbolic link, including one
            planted during the export. No archive is written.
        RoCrateReservedNameError: The capsule holds a top-level entry named
            ``ro-crate-metadata.json``. No archive is written.
        RoCrateTooLargeError: The files are over *max_bytes*. No archive is left.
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
            capsule_dir,
            files_outside_seal(capsule_dir),
            shown_manifest,
            leave_out_hidden,
            refuse,
            max_bytes,
            chosen,
        )


def _chunks(root: Path, rel: str, held: bytes | None) -> Iterator[bytes]:
    """The bytes to pack as *rel*: *held* when given, else the capsule file, in pieces."""
    if held is not None:
        yield held
        return
    with _capsule_fs.open_capsule_file(root, rel, operation=_OPERATION) as handle:
        while chunk := handle.read(_CHUNK):
            yield chunk


def _write_crate(
    capsule_dir: Path,
    output_path: Path,
    source_dir: Path,
    outside: Sequence[ExcludedFile],
    shown_manifest: Callable[[str], str] | None,
    leave_out_hidden: bool,
    refuse: Callable[[], None],
    max_bytes: int | None = None,
    chosen: bool = True,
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

    # An archive written inside its capsule never packs itself.
    # A link at a default name is replaced, so what it points to is packed like any file.
    output_resolved = (
        output_path.resolve() if chosen else output_path.parent.resolve() / output_path.name
    )
    selected = [
        rel for rel in listing.files if (listing.root / rel).resolve() != output_resolved
    ]
    reserved = sorted(rel for rel in selected if _is_reserved_root_name(rel))
    if reserved:
        # The directory name only: the API returns this message (HTTP 422), and
        # the server's absolute capsule path is not the caller's to see.
        raise RoCrateReservedNameError(
            f"capsule {capsule_dir.name} holds {', '.join(repr(r) for r in reserved)}, "
            f"which can stand for the crate's own {_METADATA_NAME}; refusing to export "
            "(it would replace the metadata in the archive or once extracted)"
        )
    # FIFOs, sockets and devices: read from the capsule itself, a sealed view copies none.
    special = list(
        listing.skipped
        if source_dir == capsule_dir
        else _capsule_fs.list_capsule(source_dir, operation=_OPERATION).skipped
    )
    hidden = 0
    if leave_out_hidden:
        hidden = sum(map(is_hidden, [*selected, *special, *(f.path for f in outside)]))
        selected = [rel for rel in selected if not is_hidden(rel)]
        special = [rel for rel in special if not is_hidden(rel)]
        outside = [f for f in outside if not is_hidden(f.path)]

    omitted = [f"{printable_name(rel)}: left out, not a regular file" for rel in special]
    packed: list[str] = []
    for rel in selected:
        reason = unsafe_name_reason(rel)
        if reason is None:
            packed.append(rel)
        else:
            omitted.append(f"{printable_name(rel)}: left out, its {reason}")

    held: dict[str, bytes] = {}
    masked = envelope = False
    if shown_manifest is not None and "capsule.yaml" in packed:
        original = read_capsule_file(listing.root, "capsule.yaml", operation=_OPERATION)
        text = original.decode("utf-8", errors="surrogateescape")
        shown = shown_manifest(text)
        masked = shown != text
        held["capsule.yaml"] = shown.encode("utf-8", errors="surrogateescape")
        if masked and SEAL_ENVELOPE in packed:
            packed.remove(SEAL_ENVELOPE)
            envelope = True

    lines = left_out_lines(hidden, manifest_masked=masked, envelope=envelope) + omitted

    refuse()

    # The path is opened only for a complete archive: a failed export leaves it as it was.
    with (
        publishing_file(output_path, chosen=chosen) as out,
        zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf,
    ):
        file_entities: list[dict[str, Any]] = []
        total = 0
        for rel in packed:
            info = zipfile.ZipInfo(rel, date_time=time.localtime()[:6])
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o600 << 16
            size = 0
            with zf.open(info, "w", force_zip64=True) as member:
                for chunk in _chunks(listing.root, rel, held.get(rel)):
                    size += len(chunk)
                    total += len(chunk)
                    if max_bytes is not None and total > max_bytes:
                        raise RoCrateTooLargeError(max_bytes)
                    member.write(chunk)
            file_entities.append(
                {
                    "@id": _entity_id(rel),
                    "@type": "File",
                    "name": rel.rsplit("/", 1)[-1],
                    "encodingFormat": _mime_type(rel),
                    "contentSize": size,
                }
            )
        metadata = _build_metadata(file_entities, run_id, complete=not (outside or lines))
        root = next(e for e in metadata["@graph"] if e["@id"] == "./")
        if outside:
            root["novafabric:notCoveredBySeal"] = [
                {**f.as_record(), "path": printable_name(f.path)} for f in outside
            ]
        if lines:
            root["novafabric:leftOut"] = ["This crate is not complete.", *lines]
        zf.writestr(
            _METADATA_NAME,
            json.dumps(metadata, indent=2, ensure_ascii=False).encode("utf-8"),
        )

    for line in omitted:
        add_export_note(f"{printable_name(capsule_dir.name)}: {line}")
    return output_path
