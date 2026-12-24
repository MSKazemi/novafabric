#!/usr/bin/env python3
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

"""Check a complete NovaFabric air-gap release directory offline, before installing it.

Experimental (issue #234, first slice). Standard library only, no network, no
Docker command. It reuses the two scripts that sit next to it, which must be
copied along with it: ``release_manifest.py`` (the artifact inventory) and
``build_compose_bundle.py`` (the Compose bundle check).

The directory holds, at its top level, the artifacts a release manifest lists:

* a NovaFabric wheel (``novafabric-<version>-*.whl``) or sdist
  (``novafabric-<version>.tar.gz``) of the manifest's version;
* the Compose bundle ``novafabric-compose-<version>.tar.gz``;
* one image archive per image the Compose bundle pins, named ``*.oci.tar``:
  an uncompressed tar holding an OCI image layout (``oci-layout``,
  ``index.json``, ``blobs/sha256/<hex>``), such as ``docker save`` writes when
  Docker uses the containerd image store;
* any other release artifact (Helm chart, SBOM);
* optionally the release manifest itself.

What it checks, all offline:

1. every artifact against the release manifest (``release_manifest.py
   verify``): present, same size and SHA-256, nothing unlisted. The directory
   is opened once and every file is opened relative to it;
2. the Compose bundle, from the same bytes that were hashed: the bundle's own
   check (pins, ports, secrets, ``SHA256SUMS``), its version, and that the
   images in ``compose.yaml`` and ``bundle.json`` agree;
3. each image archive: every blob hashes to its name; every image in
   ``index.json`` is pinned by the Compose bundle; the pinned index or
   manifest, and the config and layers of at least one platform, are present
   with the sizes their descriptors give; no blob is outside the pinned
   images; ``manifest.json`` (what ``docker load`` reads on the classic image
   store), when present, names only blobs of the pinned images;
4. every image the Compose bundle pins has such an archive, and a release
   manifest image whose repository the Compose bundle also pins has the same
   digest;
5. when the directory holds ``airgap-collection.json`` (written by
   ``collect_airgap_release.py``), what that file claims: every wheel is pinned
   by hash in ``requirements.txt`` and every pin has its wheel, no wheel is for
   another architecture, each image archive holds the collected platform, and
   the NovaFabric wheel, chart, image and chart digests and source commit are
   those of the release's own ``release-manifest.json``. Such a directory may
   say that it carries no Compose bundle and no images; then none is required.

Image checks are by content address: a blob is accepted only when its SHA-256
equals the digest that names it, starting from the digest pinned in the
verified Compose bundle. Each image archive is read once, front to back, by a
strict streaming tar reader that hashes every byte it reads; the archive
counts only when that hash and size equal the manifest's, so the bytes
inspected are the bytes listed. Reads are bounded: at most one tar block or
1 MiB at a time; a pax extended header or GNU long name over
``MAX_EXTENDED_HEADER_BYTES`` is refused unread; sparse entries, global pax
headers, links, devices and other entry types are refused before their
content is read; at most ``MAX_IMAGE_MEMBERS`` entries; JSON documents up to
``MAX_JSON_BYTES``, and at most ``MAX_KEPT_JSON_BYTES`` of them per archive
kept in memory. The Compose bundle is likewise checked from the one read of
its bytes that was hashed.

The release manifest is **not signed** in this version: this check detects a
file that changed or is missing, not a directory replaced together with its
manifest. ``--manifest-sha256`` closes that gap when you brought the manifest's
SHA-256 across separately from the directory: any other manifest is refused.
:func:`check_manifest_signature` is where a signature check goes once the
signing scheme is decided.

Usage:
    python3 verify_airgap_release.py --manifest release-manifest.json \\
        --dir novafabric-airgap-0.110.0/ [--manifest-sha256 <64 hex>] [--json]

Exit codes, as ``release_manifest.py verify``: 0 verified; 1 an artifact or
image differs or fails its check; 2 usage error (for example, ``--dir`` is a
symlink or not a directory); 3 the manifest is malformed, unreadable or not the
one ``--manifest-sha256`` names; 4 an
artifact or image archive is missing; 5 something is present that the
manifest or the Compose bundle does not list. Every problem is reported; the
exit code is the first that applies in the order 3, 1, 4, 5.
"""

from __future__ import annotations

import argparse
import functools
import hashlib
import importlib.util
import json
import os
import re
import stat
import sys
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import IO, Any

EXIT_USAGE = 2

IMAGE_ARCHIVE_SUFFIX = ".oci.tar"
OCI_LAYOUT = "oci-layout"
OCI_INDEX = "index.json"
DOCKER_MANIFEST = "manifest.json"

#: An image archive with more entries than this is refused (a real one holds
#: a few dozen: one blob per layer, config and manifest, plus three files).
MAX_IMAGE_MEMBERS = 10_000
#: Index, manifest and other JSON documents larger than this are refused unread.
MAX_JSON_BYTES = 4 << 20
#: Total size of the JSON blobs kept in memory for the checks of one archive.
MAX_KEPT_JSON_BYTES = 64 << 20
#: A pax extended header or GNU long name larger than this is refused unread.
MAX_EXTENDED_HEADER_BYTES = 64 << 10
#: How deep an index may nest other indexes.
MAX_INDEX_DEPTH = 4
#: How many unreferenced blobs to name in one problem line.
_LIST_LIMIT = 5

SIGNATURE_NOT_CHECKED = "not checked: release manifests are unsigned in this version"
DIGEST_CHECKED = "not checked, but the manifest has the SHA-256 given with --manifest-sha256"

#: Written by ``collect_airgap_release.py``: what the directory claims to hold.
COLLECTION_NAME = "airgap-collection.json"
COLLECTION_KIND = "novafabric-airgap-collection"
REQUIREMENTS_NAME = "requirements.txt"
#: The release's own signed manifest, as attached to the GitHub Release. The
#: directory has another manifest, which also lists the dependency wheels.
UPSTREAM_NAME = "release-manifest.json"
UPSTREAM_SIGNATURE_NAME = f"{UPSTREAM_NAME}.sigstore.json"
#: Collected platform -> the machine name that ends a wheel's platform tag.
WHEEL_MACHINES = {"linux/amd64": "x86_64", "linux/arm64": "aarch64"}

_CHUNK = 1 << 20
_BLOB_PATH = re.compile(r"^blobs/sha256/([0-9a-f]{64})$")
_DIGEST = re.compile(r"^sha256:([0-9a-f]{64})$")
_PINNED = re.compile(
    r"^(?P<name>[a-z0-9][a-z0-9._/-]*):(?P<tag>[A-Za-z0-9_][A-Za-z0-9_.-]{0,127})"
    r"@(?P<digest>sha256:[0-9a-f]{64})$"
)
#: The one form of requirement line the collector writes: no marker, one hash.
_REQUIREMENT = re.compile(
    r"^(?P<name>[A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[a-z0-9,._-]+\])?==(?P<version>[^\s;]+)"
    r" --hash=sha256:(?P<sha256>[0-9a-f]{64})$"
)
_IMAGE_LINE = re.compile(r"^\s*image:\s*(?P<ref>\S+)\s*$")
_LAYOUT_DIRS = frozenset({"blobs", "blobs/sha256"})


class ArchiveProblem(Exception):
    """An image archive cannot be read as an OCI image layout."""


# ── the sibling scripts ─────────────────────────────────────────────────────


@functools.cache
def _sibling(stem: str) -> ModuleType:
    """Load ``<stem>.py`` from this script's own directory (no package needed)."""
    path = Path(__file__).resolve().with_name(f"{stem}.py")
    spec = importlib.util.spec_from_file_location(f"_nova_airgap_{stem}", path)
    if spec is None or spec.loader is None or not path.is_file():
        raise ImportError(f"{path.name} must sit next to {Path(__file__).name}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def release_manifest() -> ModuleType:
    return _sibling("release_manifest")


def compose_bundle() -> ModuleType:
    return _sibling("build_compose_bundle")


# ── signature hook ──────────────────────────────────────────────────────────


def check_manifest_signature(manifest: Any) -> str:
    """Where the release-manifest signature is checked once a scheme is chosen.

    Release manifests are unsigned today, and the scheme (an offline ed25519
    key, as the air-gap tar of ``verify_airgap_bundle.py`` uses, or Sigstore)
    is not decided. This returns a status line for the report and never
    passes a manifest off as signed. A real check must run here, before any
    artifact is compared with the manifest, and fail closed.
    """
    del manifest
    return SIGNATURE_NOT_CHECKED


# ── OCI image archives ──────────────────────────────────────────────────────


@dataclass
class ImageArchive:
    """What one ``*.oci.tar`` holds, after every blob was hashed."""

    name: str
    #: pinned digest -> complete platforms ("linux/amd64", ...)
    images: dict[str, list[str]] = field(default_factory=dict)
    #: digests in index.json that the Compose bundle does not pin
    unpinned: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    #: SHA-256 and size of every byte read from the archive, in one sequential
    #: pass: the bytes inspected. The caller compares them with the manifest.
    sha256: str = ""
    size: int = 0


def _descriptor(obj: object, where: str) -> tuple[str, int]:
    """(hex digest, size) of an OCI descriptor; :class:`ArchiveProblem` if malformed."""
    if not isinstance(obj, dict):
        raise ArchiveProblem(f"{where}: descriptor is not a JSON object")
    digest, size = obj.get("digest"), obj.get("size")
    match = _DIGEST.fullmatch(digest) if isinstance(digest, str) else None
    if match is None:
        raise ArchiveProblem(f"{where}: descriptor digest {digest!r} is not sha256:<64 hex>")
    if type(size) is not int or size < 0:
        raise ArchiveProblem(f"{where}: descriptor size {size!r} is not a non-negative integer")
    return match.group(1), size


def _platform_label(descriptor: dict[str, Any]) -> str:
    platform = descriptor.get("platform")
    if not isinstance(platform, dict):
        return "unknown"
    parts = [str(platform.get("os", "unknown")), str(platform.get("architecture", "unknown"))]
    if platform.get("variant"):
        parts.append(str(platform["variant"]))
    return "/".join(parts)


# ── a strict, streaming tar reader ──────────────────────────────────────────
#
# The archive is read once, front to back, in reads of at most one block or
# _CHUNK bytes, and every byte read goes into one SHA-256: what is inspected is
# exactly what is hashed. Only the entry types an OCI layout needs are
# accepted (regular files, directories, a pax extended header or a GNU long
# name for the next entry, each at most MAX_EXTENDED_HEADER_BYTES). Sparse
# entries, global pax headers, links, devices and every other type are
# refused before any of their content is read.

_BLOCK = 512
_ZERO_BLOCK = bytes(_BLOCK)
_PAX_RECORD = re.compile(rb"^([1-9][0-9]*) ")


def _not_a_tar(why: str) -> ArchiveProblem:
    return ArchiveProblem(f"not a readable uncompressed tar ({why})")


def _number(field_bytes: bytes) -> int:
    """A tar numeric field: NUL/space-terminated octal, or positive base-256."""
    if field_bytes[0] & 0x80:
        if field_bytes[0] == 0xFF:
            raise _not_a_tar("negative number in a header")
        return int.from_bytes(bytes([field_bytes[0] & 0x7F]) + field_bytes[1:], "big")
    text = field_bytes.split(b"\0", 1)[0].strip(b" ")
    try:
        return int(text or b"0", 8)
    except ValueError:
        raise _not_a_tar("invalid number in a header") from None


def _check_header(block: bytes) -> None:
    stored = _number(block[148:156])
    summed = block[:148] + b" " * 8 + block[156:]
    if stored not in (sum(summed), sum(int.from_bytes([b], signed=True) for b in summed)):
        raise _not_a_tar("header checksum mismatch")


def _header_name(block: bytes) -> str:
    name = block[0:100].split(b"\0", 1)[0]
    if block[257:263] == b"ustar\0":  # POSIX ustar: the prefix field extends the name
        prefix = block[345:500].split(b"\0", 1)[0]
        if prefix:
            name = prefix + b"/" + name
    return _decode_name(name)


def _decode_name(raw: bytes) -> str:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        raise _not_a_tar("an entry name is not UTF-8") from None


def _parse_pax(records: bytes) -> tuple[str | None, int | None]:
    """(path, size) overrides from a pax extended header; refuses sparse records."""
    path: str | None = None
    size: int | None = None
    pos = 0
    while pos < len(records):
        match = _PAX_RECORD.match(records[pos:])
        length = int(match.group(1)) if match else 0
        record = records[pos : pos + length]
        if not match or len(record) != length or not record.endswith(b"\n"):
            raise _not_a_tar("malformed pax extended header")
        key, sep, value = record[len(match.group(0)) : -1].partition(b"=")
        if not sep:
            raise _not_a_tar("malformed pax extended header")
        if key.startswith(b"GNU.sparse"):
            raise ArchiveProblem("holds a sparse entry; sparse entries are refused")
        if key == b"path":
            path = _decode_name(value)
        elif key == b"size":
            if not value.isdigit():
                raise _not_a_tar("invalid size in a pax extended header")
            size = int(value)
        pos += length
    return path, size


@dataclass
class _Entry:
    name: str
    directory: bool
    size: int


class _TarStream:
    """Sequential, bounded reads of one tar; hashes every byte it reads."""

    def __init__(self, handle: IO[bytes]) -> None:
        self.handle = handle
        self.digest = hashlib.sha256()
        self.size = 0

    def read(self, n: int) -> bytes:
        """Exactly *n* bytes (``n <= _CHUNK``), or fewer only at end of file."""
        parts: list[bytes] = []
        wanted = n
        while wanted:
            data = self.handle.read(wanted)
            if not data:
                break
            parts.append(data)
            wanted -= len(data)
        data = b"".join(parts)
        self.digest.update(data)
        self.size += len(data)
        return data

    def exactly(self, n: int, what: str) -> bytes:
        data = self.read(n)
        if len(data) != n:
            raise _not_a_tar(f"truncated {what}")
        return data

    def content(self, size: int, sink: Callable[[bytes], object] | None = None) -> None:
        """Read *size* bytes of entry content and its padding, feeding *sink*."""
        remaining = size
        while remaining:
            chunk = self.exactly(min(remaining, _CHUNK), "entry")
            if sink is not None:
                sink(chunk)
            remaining -= len(chunk)
        self.exactly(-size % _BLOCK, "entry padding")

    def drain(self) -> None:
        """Hash whatever follows the end-of-archive marker, to the end of the file."""
        while self.read(_CHUNK):
            pass

    def entries(self) -> Iterator[_Entry]:
        """Yield each entry's header; the caller must consume its content."""
        count = 0
        pending_path: str | None = None
        pending_size: int | None = None
        pending = False
        while True:
            block = self.read(_BLOCK)
            if not block or block == _ZERO_BLOCK:
                if pending:
                    raise _not_a_tar("an extended header is not followed by an entry")
                return
            if len(block) != _BLOCK:
                raise _not_a_tar("truncated header")
            _check_header(block)
            typeflag = block[156:157]
            size = _number(block[124:136])
            if typeflag in (b"x", b"L"):
                if pending:
                    raise _not_a_tar("consecutive extended headers are refused")
                if size > MAX_EXTENDED_HEADER_BYTES:
                    raise ArchiveProblem(
                        f"an extended header of {size} bytes is over the "
                        f"{MAX_EXTENDED_HEADER_BYTES}-byte limit"
                    )
                data = self.exactly(size, "extended header")
                self.exactly(-size % _BLOCK, "extended header padding")
                if typeflag == b"x":
                    pending_path, pending_size = _parse_pax(data)
                else:
                    pending_path = _decode_name(data.split(b"\0", 1)[0])
                pending = True
                continue
            if typeflag == b"S":
                raise ArchiveProblem("holds a sparse entry; sparse entries are refused")
            if typeflag == b"g":
                raise ArchiveProblem("holds a global pax header; it is refused")
            count += 1
            if count > MAX_IMAGE_MEMBERS:
                raise ArchiveProblem(f"holds more than {MAX_IMAGE_MEMBERS} entries")
            name = pending_path if pending_path is not None else _header_name(block)
            if pending_size is not None:
                size = pending_size
            pending_path, pending_size, pending = None, None, False
            if typeflag == b"5" or (typeflag == b"\0" and name.endswith("/")):
                if size:
                    raise _not_a_tar(f"directory {name!r} has content")
                yield _Entry(name=name, directory=True, size=0)
            elif typeflag in (b"0", b"\0"):
                yield _Entry(name=name, directory=False, size=size)
            else:
                raise ArchiveProblem(
                    f"entry {name!r} is not a regular file (type {typeflag!r}; links, "
                    "devices and other entry types are refused)"
                )


class _Layout:
    """One sequential pass over an image archive: every blob hashed against its
    name, the small JSON documents kept for the checks that follow."""

    def __init__(self, archive: ImageArchive) -> None:
        self.archive = archive
        self.blobs: dict[str, int] = {}  # hex -> size, content verified
        self.documents: dict[str, bytes] = {}  # hex -> bytes, for blobs that look like JSON
        self.files: dict[str, bytes | None] = {}  # layout files; None = over MAX_JSON_BYTES
        self.kept = 0

    def scan(self, stream: _TarStream) -> None:
        seen: set[str] = set()
        for entry in stream.entries():
            name = entry.name[2:] if entry.name.startswith("./") else entry.name
            name = name.rstrip("/") if entry.directory else name
            if name in seen:
                self.archive.problems.append(f"entry {name!r} appears more than once")
                stream.content(entry.size)
                continue
            seen.add(name)
            if entry.directory:
                if name not in _LAYOUT_DIRS and name not in ("", "."):
                    self.archive.problems.append(f"unexpected directory {name!r}")
                continue
            blob = _BLOB_PATH.fullmatch(name)
            if blob is not None:
                self._blob(stream, blob.group(1), entry.size)
            elif name in (OCI_LAYOUT, OCI_INDEX, DOCKER_MANIFEST):
                if entry.size > MAX_JSON_BYTES:
                    self.files[name] = None
                    stream.content(entry.size)
                else:
                    parts: list[bytes] = []
                    stream.content(entry.size, parts.append)
                    self.files[name] = b"".join(parts)
            else:
                self.archive.problems.append(f"unexpected entry {name!r}")
                stream.content(entry.size)

    def _blob(self, stream: _TarStream, hex_digest: str, size: int) -> None:
        digest = hashlib.sha256()
        parts: list[bytes] = []
        keep = size <= MAX_JSON_BYTES and self.kept + size <= MAX_KEPT_JSON_BYTES

        def sink(chunk: bytes) -> None:
            digest.update(chunk)
            if keep and (parts or chunk.lstrip()[:1] in (b"{", b"[")):
                parts.append(chunk)

        stream.content(size, sink)
        actual = digest.hexdigest()
        if actual != hex_digest:
            self.archive.problems.append(
                f"blob {hex_digest[:12]}… does not match its digest "
                f"(content hashes to {actual[:12]}…)"
            )
            return
        self.blobs[hex_digest] = size
        if parts:
            self.documents[hex_digest] = b"".join(parts)
            self.kept += size

    def file_json(self, name: str) -> Any:
        data = self.files.get(name)
        if data is None:
            raise ArchiveProblem(f"{name} is larger than {MAX_JSON_BYTES} bytes")
        return _loads(data, name)

    def blob_json(self, hex_digest: str, label: str) -> Any:
        data = self.documents.get(hex_digest)
        if data is None:
            raise ArchiveProblem(
                f"{label} is not a JSON document of at most {MAX_JSON_BYTES} bytes"
            )
        return _loads(data, label)

    def walk(self, descriptor: dict[str, Any], depth: int, reachable: set[str]) -> list[str]:
        """Complete platforms under *descriptor*; adds every blob it uses to *reachable*.

        A child manifest of an index that is absent is a platform not
        included (``docker save`` keeps only the local ones); a manifest that
        is present must have its config and every layer.
        """
        hex_digest, size = _descriptor(descriptor, "image")
        actual = self.blobs.get(hex_digest)
        if actual is None:
            raise ArchiveProblem(f"blob {hex_digest[:12]}… is missing")
        if actual != size:
            raise ArchiveProblem(
                f"blob {hex_digest[:12]}… is {actual} bytes, its descriptor says {size}"
            )
        reachable.add(hex_digest)
        doc = self.blob_json(hex_digest, f"blob {hex_digest[:12]}…")
        if not isinstance(doc, dict):
            raise ArchiveProblem(f"blob {hex_digest[:12]}… is not a JSON object")
        if isinstance(doc.get("manifests"), list):
            if depth >= MAX_INDEX_DEPTH:
                raise ArchiveProblem(f"indexes nest deeper than {MAX_INDEX_DEPTH}")
            platforms: list[str] = []
            for child in doc["manifests"]:
                child_hex, _ = _descriptor(child, f"index {hex_digest[:12]}…")
                if child_hex in self.blobs:
                    platforms += self.walk(child, depth + 1, reachable)
            return platforms
        if "config" in doc and isinstance(doc.get("layers"), list):
            parts = [doc["config"], *doc["layers"]]
            for part in parts:
                part_hex, part_size = _descriptor(part, f"manifest {hex_digest[:12]}…")
                part_actual = self.blobs.get(part_hex)
                if part_actual is None:
                    raise ArchiveProblem(
                        f"manifest {hex_digest[:12]}… needs blob {part_hex[:12]}…, which is missing"
                    )
                if part_actual != part_size:
                    raise ArchiveProblem(
                        f"blob {part_hex[:12]}… is {part_actual} bytes, "
                        f"manifest {hex_digest[:12]}… says {part_size}"
                    )
                reachable.add(part_hex)
            label = _platform_label(descriptor)
            if label == "unknown":
                label = self._config_platform(doc["config"])
            return [label]
        raise ArchiveProblem(f"blob {hex_digest[:12]}… is neither an image index nor a manifest")

    def _config_platform(self, config: dict[str, Any]) -> str:
        config_hex, _ = _descriptor(config, "config")
        doc = self.blob_json(config_hex, f"config {config_hex[:12]}…")
        if not isinstance(doc, dict):
            return "unknown"
        return f"{doc.get('os', 'unknown')}/{doc.get('architecture', 'unknown')}"


def _loads(data: bytes, label: str) -> Any:
    try:
        return json.loads(data)
    except (ValueError, RecursionError) as exc:
        raise ArchiveProblem(f"{label} is not valid JSON") from exc


def inspect_image_archive(handle: IO[bytes], name: str, pinned: set[str]) -> ImageArchive:
    """Check one image archive (an uncompressed tar of an OCI layout) offline.

    *pinned* holds ``sha256:<hex>`` digests from the Compose bundle. The
    archive is read once, from its start to its end, and ``sha256``/``size``
    in the result cover exactly the bytes inspected. Every problem is
    collected in the result; nothing here needs the network.
    """
    archive = ImageArchive(name=name)
    stream = _TarStream(handle)
    layout = _Layout(archive)
    try:
        layout.scan(stream)
    except ArchiveProblem as exc:
        archive.problems.append(str(exc))
    stream.drain()
    archive.sha256, archive.size = stream.digest.hexdigest(), stream.size
    if archive.problems:
        return archive
    try:
        _classify(layout, archive, pinned)
    except ArchiveProblem as exc:
        archive.problems.append(str(exc))
    return archive


def _classify(layout: _Layout, archive: ImageArchive, pinned: set[str]) -> None:
    for required in (OCI_LAYOUT, OCI_INDEX):
        if required not in layout.files:
            archive.problems.append(f"{required} is missing; not an OCI image layout")
    if archive.problems:
        return
    index = layout.file_json(OCI_INDEX)
    roots = index.get("manifests") if isinstance(index, dict) else None
    if not isinstance(roots, list) or not roots:
        archive.problems.append(f"{OCI_INDEX} lists no image")
        return
    reachable: set[str] = set()
    for position, root in enumerate(roots):
        root_hex, _ = _descriptor(root, f"{OCI_INDEX} entry {position}")
        digest = f"sha256:{root_hex}"
        if digest not in pinned:
            archive.unpinned.append(digest)
            continue
        try:
            platforms = layout.walk(root, 0, reachable)
        except ArchiveProblem as exc:
            archive.problems.append(f"image {digest}: {exc}")
            continue
        runnable = sorted({p for p in platforms if not p.startswith("unknown")})
        if not runnable:
            archive.problems.append(
                f"image {digest}: no platform is complete (config and every layer)"
            )
            continue
        archive.images[digest] = runnable
    if archive.unpinned:
        return
    stray = sorted(set(layout.blobs) - reachable)
    if stray:
        shown = ", ".join(f"{h[:12]}…" for h in stray[:_LIST_LIMIT])
        archive.problems.append(f"{len(stray)} blob(s) belong to no pinned image: {shown}")
    if DOCKER_MANIFEST in layout.files:
        archive.problems += _check_docker_manifest(layout.file_json(DOCKER_MANIFEST), reachable)


def _check_docker_manifest(doc: Any, reachable: set[str]) -> list[str]:
    """``manifest.json`` may name only blobs that belong to a pinned image."""
    if not isinstance(doc, list):
        return [f"{DOCKER_MANIFEST} is not a JSON list"]
    problems: list[str] = []
    for position, entry in enumerate(doc):
        if not isinstance(entry, dict):
            problems.append(f"{DOCKER_MANIFEST} entry {position} is not a JSON object")
            continue
        layers = entry.get("Layers")
        paths = [entry.get("Config"), *(layers if isinstance(layers, list) else [None])]
        for path in paths:
            match = _BLOB_PATH.fullmatch(path) if isinstance(path, str) else None
            if match is None or match.group(1) not in reachable:
                problems.append(
                    f"{DOCKER_MANIFEST} entry {position} names {path!r}, "
                    "which is not a blob of a pinned image"
                )
    return problems


# ── the directory check ─────────────────────────────────────────────────────


@dataclass
class AirgapReport:
    """The release-manifest report plus what the air-gap checks found."""

    base: Any  # release_manifest.VerifyReport
    signature: str = SIGNATURE_NOT_CHECKED
    compose_bundle: str | None = None
    images_checked: list[dict[str, Any]] = field(default_factory=list)

    def exit_code(self) -> int:
        code: int = self.base.exit_code()
        return code

    def as_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = self.base.as_dict()
        data["manifest_signature"] = self.signature
        data["compose_bundle"] = self.compose_bundle
        data["images_checked_offline"] = self.images_checked
        return data


def _open_verified(dir_fd: int, name: str) -> IO[bytes]:
    rm = release_manifest()
    fd = rm.open_beneath(dir_fd, name)
    try:
        regular = stat.S_ISREG(os.fstat(fd).st_mode)
    except BaseException:
        os.close(fd)
        raise
    if not regular:
        os.close(fd)
        raise rm.NotRegularFile(f"{name}: not a regular file")
    return os.fdopen(fd, "rb", closefd=True)


def _compose_pins(dir_fd: int, name: str, expected: dict[str, Any], version: str) -> list[str]:
    """Pinned image references of the Compose bundle, read from the bytes hashed here.

    Raises ``ValueError`` naming every problem.
    """
    cb = compose_bundle()
    with _open_verified(dir_fd, name) as handle:
        data = handle.read(cb.MAX_ARCHIVE_BYTES + 1)
    if len(data) != expected["size"] or hashlib.sha256(data).hexdigest() != expected["sha256"]:
        raise ValueError("changed after it was hashed, or is over the Compose bundle size limit")
    try:
        top, files, problems = cb.read_bundle(data)
        problems = problems + cb.check_files(files)
    except cb.BundleError as exc:
        raise ValueError(str(exc)) from exc
    if top != f"novafabric-compose-{version}":
        problems.append(f"top-level directory {top!r} is not novafabric-compose-{version}")
    try:
        info = json.loads(files.get(cb.INFO_NAME, b"{}"))
    except ValueError:
        info = {}
    images = info.get("images") if isinstance(info, dict) else None
    if not isinstance(info, dict) or info.get("version") != version:
        problems.append(f"{cb.INFO_NAME} does not give version {version}")
    if not isinstance(images, list) or not all(isinstance(i, str) for i in images):
        problems.append(f"{cb.INFO_NAME} has no list of image references")
        images = []
    compose_text = files.get(cb.COMPOSE_NAME, b"").decode("utf-8", errors="replace")
    in_compose = sorted(
        m.group("ref") for line in compose_text.splitlines() if (m := _IMAGE_LINE.match(line))
    )
    if in_compose != sorted(images):
        problems.append(f"the images in {cb.COMPOSE_NAME} and {cb.INFO_NAME} differ")
    for ref in images:
        if not _PINNED.fullmatch(ref):
            problems.append(f"image {ref!r} is not pinned as name:tag@sha256:<64 hex>")
    if problems:
        raise ValueError("; ".join(problems))
    return sorted(images)


def _read_listed(dir_fd: int, name: str, expected: dict[str, Any]) -> bytes:
    """The bytes of a small listed file, only if they are the bytes the manifest lists."""
    with _open_verified(dir_fd, name) as handle:
        data = handle.read(MAX_JSON_BYTES + 1)
    if len(data) != expected["size"] or hashlib.sha256(data).hexdigest() != expected["sha256"]:
        raise ValueError(f"changed after it was hashed, or is over {MAX_JSON_BYTES} bytes")
    return data


def _normalized(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _check_wheels(raw: bytes, listed: dict[str, dict[str, Any]], info: dict[str, Any]) -> list[str]:
    """Wheels and hashed pins must match one to one, for the collected platform."""
    problems: list[str] = []
    pins: dict[str, tuple[str, str]] = {}  # sha256 -> (normalized name, version)
    names: set[str] = set()
    for number, line in enumerate(raw.decode("utf-8", errors="replace").splitlines(), 1):
        match = _REQUIREMENT.fullmatch(line)
        if match is None:
            problems.append(f"line {number} is not 'name==version --hash=sha256:<64 hex>'")
            continue
        name = _normalized(match.group("name"))
        if name in names:
            problems.append(f"line {number} pins {name} a second time")
        names.add(name)
        pins[match.group("sha256")] = (name, match.group("version"))
    machine = WHEEL_MACHINES[info["platform"]]
    held: set[str] = set()
    for file_name in sorted(n for n in listed if n.endswith(".whl")):
        parts = file_name[: -len(".whl")].split("-")
        sha256 = listed[file_name]["sha256"]
        held.add(sha256)
        if len(parts) not in (5, 6):
            problems.append(f"{file_name} is not a wheel file name")
        elif pins.get(sha256) != (_normalized(parts[0]), parts[1]):
            problems.append(f"{file_name} is not pinned with its SHA-256")
        elif parts[-1] != "any" and not all(t.endswith(machine) for t in parts[-1].split(".")):
            problems.append(f"{file_name} is not for {info['platform']}")
    for sha256, (name, version) in sorted(pins.items(), key=lambda item: item[1]):
        if sha256 not in held:
            problems.append(f"no wheel for {name}=={version}")
    if ("novafabric", info["version"]) not in pins.values():
        problems.append(f"novafabric=={info['version']} is not pinned")
    return problems


def _check_upstream(raw: bytes, manifest: Any, listed: dict[str, dict[str, Any]]) -> list[str]:
    """The directory's manifest must repeat what the release's own manifest says."""
    rm = release_manifest()
    try:
        upstream = rm.parse_manifest(raw)
    except rm.ManifestError as exc:
        return [str(exc)]
    problems = [
        f"its {key} is not the {key} of the directory's manifest"
        for key in ("version", "source", "images", "charts")
        if upstream.get(key) != manifest.data.get(key)
    ]
    released = {a["name"]: a for a in upstream["artifacts"]}
    version = manifest.data["version"]
    compose_name = f"novafabric-compose-{version}.tar.gz"
    ours = [
        n
        for n in listed
        if n != compose_name
        and (n.endswith(".tgz") or _normalized(n).startswith(("novafabric-", "novafabric.")))
        and not n.endswith((IMAGE_ARCHIVE_SUFFIX, ".sigstore.json"))
    ]
    for name in sorted(ours):
        if name not in released:
            problems.append(f"it does not list {name}")
        elif released[name] != listed[name]:
            problems.append(f"it lists another size or SHA-256 for {name}")
    for name, artifact in sorted(released.items()):
        if artifact["kind"] in ("wheel", "helm-chart") and name not in listed:
            problems.append(f"it lists {name}, which the directory's manifest does not")
    return problems


def _check_collection(
    manifest: Any, dir_fd: int, base: Any, listed: dict[str, dict[str, Any]], verified: set[str]
) -> dict[str, Any] | None:
    """Check a collected directory's own claims; None when it is not one (or is malformed).

    ``None`` keeps the stricter rule: a Compose bundle and its images are required.
    """
    rm = release_manifest()
    if COLLECTION_NAME not in listed:
        return None
    for required in (REQUIREMENTS_NAME, UPSTREAM_NAME, UPSTREAM_SIGNATURE_NAME):
        if required not in listed:
            base.missing.append(f"{required} (a collected directory must list it)")
    if COLLECTION_NAME not in verified:
        return None  # already reported against the manifest

    def load(name: str) -> bytes | None:
        if name not in verified:
            return None
        try:
            return _read_listed(dir_fd, name, listed[name])
        except (ValueError, OSError, rm.NotRegularFile, rm.UnsafePath) as exc:
            base.mismatched.append(f"{name}: {exc}")
            return None

    raw = load(COLLECTION_NAME)
    if raw is None:
        return None
    try:
        info = _loads(raw, COLLECTION_NAME)
    except ArchiveProblem as exc:
        base.mismatched.append(str(exc))
        return None
    if (
        not isinstance(info, dict)
        or info.get("kind") != COLLECTION_KIND
        or info.get("format_version") != 1
        or info.get("version") != manifest.data["version"]
        or not isinstance(info.get("platform"), str)
        or info["platform"] not in WHEEL_MACHINES
        or not isinstance(info.get("compose"), bool)
    ):
        base.mismatched.append(
            f"{COLLECTION_NAME}: not a version-1 collection of {manifest.data['version']} "
            f"for one of {', '.join(WHEEL_MACHINES)}"
        )
        return None
    if (raw := load(REQUIREMENTS_NAME)) is not None:
        base.mismatched += [f"{REQUIREMENTS_NAME}: {p}" for p in _check_wheels(raw, listed, info)]
    if (raw := load(UPSTREAM_NAME)) is not None:
        base.mismatched += [f"{UPSTREAM_NAME}: {p}" for p in _check_upstream(raw, manifest, listed)]
    if not info["compose"] and f"novafabric-compose-{info['version']}.tar.gz" in listed:
        base.mismatched.append(f"{COLLECTION_NAME}: says there is no Compose bundle, but one is")
    return info


def _check_contents(manifest: Any, dir_fd: int, report: AirgapReport) -> None:
    rm = release_manifest()
    base = report.base
    version: str = manifest.data["version"]
    listed: dict[str, dict[str, Any]] = {a["name"]: a for a in manifest.data["artifacts"]}
    verified = set(base.verified)

    distributions = [
        n
        for n in listed
        if n == f"novafabric-{version}.tar.gz"
        or (n.startswith(f"novafabric-{version}-") and n.endswith(".whl"))
    ]
    if not distributions:
        base.missing.append(
            f"novafabric-{version}-*.whl or novafabric-{version}.tar.gz "
            "(the manifest lists no NovaFabric wheel or sdist of its version)"
        )

    collection = _check_collection(manifest, dir_fd, base, listed, verified)
    pins: list[str] = []
    compose_name = f"novafabric-compose-{version}.tar.gz"
    if compose_name not in listed:
        if collection is None or collection["compose"]:
            base.missing.append(f"{compose_name} (the manifest lists no Compose bundle)")
    elif compose_name in verified:
        report.compose_bundle = compose_name
        try:
            pins = _compose_pins(dir_fd, compose_name, listed[compose_name], version)
        except (ValueError, OSError, rm.NotRegularFile, rm.UnsafePath) as exc:
            base.mismatched.append(f"{compose_name}: {exc}")
    pinned = {_PINNED.fullmatch(ref).group("digest"): ref for ref in pins}  # type: ignore[union-attr]

    found: dict[str, tuple[str, list[str]]] = {}
    for name in sorted(n for n in listed if n.endswith(IMAGE_ARCHIVE_SUFFIX)):
        if name not in verified:
            continue  # already reported against the manifest
        try:
            with _open_verified(dir_fd, name) as handle:
                archive = inspect_image_archive(handle, name, set(pinned))
        except (OSError, rm.NotRegularFile, rm.UnsafePath) as exc:
            base.mismatched.append(f"{name}: {exc}")
            continue
        expected = listed[name]
        if (archive.size, archive.sha256) != (expected["size"], expected["sha256"]):
            # The inspection read the file once, end to end, and hashed every
            # byte; only bytes equal to the manifest's count.
            base.mismatched.append(
                f"{name}: changed after it was checked against the manifest; "
                "the bytes inspected are not the bytes listed"
            )
            continue
        base.mismatched += [f"{name}: {problem}" for problem in archive.problems]
        base.extra += [
            f"{name}: holds image {digest}, which the Compose bundle does not pin"
            for digest in archive.unpinned
        ]
        for digest, platforms in archive.images.items():
            found.setdefault(digest, (name, platforms))

    for digest, ref in sorted(pinned.items(), key=lambda item: item[1]):
        if digest not in found:
            base.missing.append(
                f"image archive for {ref} (no *{IMAGE_ARCHIVE_SUFFIX} holds a complete "
                "platform of this digest)"
            )
            continue
        archive_name, platforms = found[digest]
        if collection is not None and not any(
            p == collection["platform"] or p.startswith(collection["platform"] + "/")
            for p in platforms
        ):
            base.mismatched.append(
                f"{archive_name}: holds {', '.join(platforms)}, not {collection['platform']}"
            )
        report.images_checked.append(
            {"reference": ref, "archive": archive_name, "platforms": platforms}
        )

    pinned_by_repo: dict[str, set[str]] = {}
    for digest, ref in pinned.items():
        repository = _PINNED.fullmatch(ref).group("name")  # type: ignore[union-attr]
        pinned_by_repo.setdefault(repository, set()).add(digest)
    still_unchecked = []
    for image in manifest.data["images"]:
        reference = f"{image['repository']}@{image['digest']}"
        repo_pins = pinned_by_repo.get(image["repository"])
        if repo_pins is not None and image["digest"] not in repo_pins:
            base.mismatched.append(
                f"release manifest image {reference} is not the digest the Compose bundle "
                f"pins for {image['repository']}"
            )
        if image["digest"] not in found:
            still_unchecked.append(reference)
    base.images_unchecked = still_unchecked


def verify_airgap_dir(
    manifest_path: Path, directory: Path, manifest_sha256: str | None = None
) -> AirgapReport:
    """Run every check on *directory*; raises ``DirectoryRefused`` for a bad ``--dir``.

    With *manifest_sha256*, a manifest with any other SHA-256 is refused before
    a single artifact is read.
    """
    rm = release_manifest()
    dir_fd = rm.open_directory(directory)
    try:
        try:
            manifest = rm.load_manifest(manifest_path)
        except rm.ManifestError as exc:
            return AirgapReport(base=rm.VerifyReport(malformed=str(exc)))
        signature = check_manifest_signature(manifest)
        if manifest_sha256 is not None:
            actual = hashlib.sha256(manifest.raw).hexdigest()
            if actual != manifest_sha256:
                why = f"its SHA-256 is {actual}, not the {manifest_sha256} you gave"
                return AirgapReport(base=rm.VerifyReport(malformed=why))
            signature = DIGEST_CHECKED
        report = AirgapReport(base=None, signature=signature)
        report.base = rm.verify_artifacts(manifest, dir_fd)
        _check_contents(manifest, dir_fd, report)
        return report
    finally:
        os.close(dir_fd)


# ── CLI ─────────────────────────────────────────────────────────────────────


def _print_text(report: AirgapReport) -> None:
    base = report.base
    print(f"WARNING: manifest signature {report.signature}", file=sys.stderr)
    if base.malformed is not None:
        print(f"MALFORMED manifest: {base.malformed}")
    for name in base.verified:
        print(f"ok        {name}")
    for image in report.images_checked:
        platforms = ", ".join(image["platforms"])
        print(f"ok        image {image['reference']} in {image['archive']} ({platforms})")
    for line in base.mismatched:
        print(f"MISMATCH  {line}")
    for name in base.missing:
        print(f"MISSING   {name}")
    for name in base.extra:
        print(f"EXTRA     {name}")
    for reference in base.images_unchecked:
        print(f"not checked offline: image {reference} (no archive of it in the directory)")
    for reference in base.charts_unchecked:
        print(f"not checked offline: chart {reference} (a registry digest needs the network)")
    if report.exit_code() == 0:
        print(
            f"verified {len(base.verified)} artifact(s) and "
            f"{len(report.images_checked)} image(s) offline"
        )
    else:
        print("verification FAILED")


def _sha256_argument(value: str) -> str:
    if not re.fullmatch(r"[0-9a-f]{64}", value):
        raise argparse.ArgumentTypeError("expected 64 lowercase hex characters")
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="verify_airgap_release.py",
        description=(
            "Check a complete NovaFabric air-gap release directory offline "
            "(experimental; the release manifest is unsigned in this version)."
        ),
    )
    parser.add_argument("--manifest", required=True, type=Path, help="the release manifest")
    parser.add_argument(
        "--dir",
        required=True,
        type=Path,
        help="directory holding the artifacts, the Compose bundle and the *.oci.tar archives",
    )
    parser.add_argument(
        "--manifest-sha256",
        type=_sha256_argument,
        metavar="HEX",
        help="refuse any manifest but the one with this SHA-256; bring the value across "
        "separately from the directory",
    )
    parser.add_argument("--json", action="store_true", help="print a machine-readable report")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        rm = release_manifest()
        compose_bundle()
    except (ImportError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_USAGE
    try:
        report = verify_airgap_dir(args.manifest, args.dir, args.manifest_sha256)
    except rm.DirectoryRefused as exc:
        print(f"error: --dir {exc}", file=sys.stderr)
        return EXIT_USAGE
    if args.json:
        print(json.dumps(report.as_dict(), indent=2, sort_keys=True))
    else:
        _print_text(report)
    return report.exit_code()


if __name__ == "__main__":
    sys.exit(main())
