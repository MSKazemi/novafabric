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
   digest.

Image checks are by content address: a blob is accepted only when its SHA-256
equals the digest that names it, starting from the digest pinned in the
verified Compose bundle. Reads are bounded: JSON documents are read up to
``MAX_JSON_BYTES``, an image archive may hold at most ``MAX_IMAGE_MEMBERS``
entries, and blobs are hashed in chunks.

The release manifest is **not signed** in this version: this check detects a
file that changed or is missing, not a directory replaced together with its
manifest. :func:`check_manifest_signature` is where a signature check goes once
the signing scheme is decided.

Usage:
    python3 verify_airgap_release.py --manifest release-manifest.json \\
        --dir novafabric-airgap-0.110.0/ [--json]

Exit codes, as ``release_manifest.py verify``: 0 verified; 1 an artifact or
image differs or fails its check; 2 usage error (for example, ``--dir`` is a
symlink or not a directory); 3 the manifest is malformed or unreadable; 4 an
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
import tarfile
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
#: How deep an index may nest other indexes.
MAX_INDEX_DEPTH = 4
#: How many unreferenced blobs to name in one problem line.
_LIST_LIMIT = 5

SIGNATURE_NOT_CHECKED = "not checked: release manifests are unsigned in this version"

_CHUNK = 1 << 20
_BLOB_PATH = re.compile(r"^blobs/sha256/([0-9a-f]{64})$")
_DIGEST = re.compile(r"^sha256:([0-9a-f]{64})$")
_PINNED = re.compile(
    r"^(?P<name>[a-z0-9][a-z0-9._/-]*):(?P<tag>[A-Za-z0-9_][A-Za-z0-9_.-]{0,127})"
    r"@(?P<digest>sha256:[0-9a-f]{64})$"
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


class _Layout:
    """The members of one image archive, with every blob already hashed."""

    def __init__(self, tar: tarfile.TarFile, archive: ImageArchive) -> None:
        self.tar = tar
        self.archive = archive
        self.blobs: dict[str, tarfile.TarInfo] = {}
        self.files: dict[str, tarfile.TarInfo] = {}

    def scan(self) -> None:
        """Hash every blob against its name; refuse anything that is not layout."""
        seen: set[str] = set()
        count = 0
        for info in self.tar:
            count += 1
            if count > MAX_IMAGE_MEMBERS:
                raise ArchiveProblem(f"holds more than {MAX_IMAGE_MEMBERS} entries")
            name = info.name[2:] if info.name.startswith("./") else info.name
            name = name.rstrip("/") if info.isdir() else name
            if name in seen:
                self.archive.problems.append(f"entry {name!r} appears more than once")
                continue
            seen.add(name)
            if info.isdir():
                if name not in _LAYOUT_DIRS and name not in ("", "."):
                    self.archive.problems.append(f"unexpected directory {name!r}")
                continue
            if not info.isreg():
                self.archive.problems.append(
                    f"entry {name!r} is not a regular file (links and devices are refused)"
                )
                continue
            blob = _BLOB_PATH.fullmatch(name)
            if blob is not None:
                digest = self._hash(info)
                if digest != blob.group(1):
                    self.archive.problems.append(
                        f"blob {blob.group(1)[:12]}… does not match its digest "
                        f"(content hashes to {digest[:12]}…)"
                    )
                    continue
                self.blobs[blob.group(1)] = info
            elif name in (OCI_LAYOUT, OCI_INDEX, DOCKER_MANIFEST):
                self.files[name] = info
            else:
                self.archive.problems.append(f"unexpected entry {name!r}")

    def _hash(self, info: tarfile.TarInfo) -> str:
        handle = self.tar.extractfile(info)
        if handle is None:  # pragma: no cover - regular members always have a handle
            raise ArchiveProblem(f"entry {info.name!r} cannot be read")
        digest = hashlib.sha256()
        while chunk := handle.read(_CHUNK):
            digest.update(chunk)
        return digest.hexdigest()

    def json(self, info: tarfile.TarInfo, label: str) -> Any:
        if info.size > MAX_JSON_BYTES:
            raise ArchiveProblem(f"{label} is larger than {MAX_JSON_BYTES} bytes")
        handle = self.tar.extractfile(info)
        if handle is None:  # pragma: no cover
            raise ArchiveProblem(f"{label} cannot be read")
        try:
            return json.loads(handle.read(MAX_JSON_BYTES + 1))
        except (ValueError, RecursionError) as exc:
            raise ArchiveProblem(f"{label} is not valid JSON") from exc

    def walk(self, descriptor: dict[str, Any], depth: int, reachable: set[str]) -> list[str]:
        """Complete platforms under *descriptor*; adds every blob it uses to *reachable*.

        A child manifest of an index that is absent is a platform not
        included (``docker save`` keeps only the local ones); a manifest that
        is present must have its config and every layer.
        """
        hex_digest, size = _descriptor(descriptor, "image")
        info = self.blobs.get(hex_digest)
        if info is None:
            raise ArchiveProblem(f"blob {hex_digest[:12]}… is missing")
        if info.size != size:
            raise ArchiveProblem(
                f"blob {hex_digest[:12]}… is {info.size} bytes, its descriptor says {size}"
            )
        reachable.add(hex_digest)
        doc = self.json(info, f"blob {hex_digest[:12]}…")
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
                part_info = self.blobs.get(part_hex)
                if part_info is None:
                    raise ArchiveProblem(
                        f"manifest {hex_digest[:12]}… needs blob {part_hex[:12]}…, which is missing"
                    )
                if part_info.size != part_size:
                    raise ArchiveProblem(
                        f"blob {part_hex[:12]}… is {part_info.size} bytes, "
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
        doc = self.json(self.blobs[config_hex], f"config {config_hex[:12]}…")
        if not isinstance(doc, dict):
            return "unknown"
        return f"{doc.get('os', 'unknown')}/{doc.get('architecture', 'unknown')}"


def inspect_image_archive(handle: IO[bytes], name: str, pinned: set[str]) -> ImageArchive:
    """Check one image archive (an uncompressed tar of an OCI layout) offline.

    *pinned* holds ``sha256:<hex>`` digests from the Compose bundle. Every
    problem is collected in the result; nothing here needs the network.
    """
    archive = ImageArchive(name=name)
    try:
        with tarfile.open(fileobj=handle, mode="r:") as tar:
            layout = _Layout(tar, archive)
            layout.scan()
            for required in (OCI_LAYOUT, OCI_INDEX):
                if required not in layout.files:
                    archive.problems.append(f"{required} is missing; not an OCI image layout")
            if archive.problems:
                return archive
            index = layout.json(layout.files[OCI_INDEX], OCI_INDEX)
            roots = index.get("manifests") if isinstance(index, dict) else None
            if not isinstance(roots, list) or not roots:
                archive.problems.append(f"{OCI_INDEX} lists no image")
                return archive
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
            if not archive.unpinned:
                stray = sorted(set(layout.blobs) - reachable)
                if stray:
                    shown = ", ".join(f"{h[:12]}…" for h in stray[:_LIST_LIMIT])
                    archive.problems.append(
                        f"{len(stray)} blob(s) belong to no pinned image: {shown}"
                    )
            if DOCKER_MANIFEST in layout.files and not archive.unpinned:
                archive.problems += _check_docker_manifest(
                    layout.json(layout.files[DOCKER_MANIFEST], DOCKER_MANIFEST), reachable
                )
    except ArchiveProblem as exc:
        archive.problems.append(str(exc))
    except (tarfile.TarError, EOFError) as exc:
        archive.problems.append(f"not a readable uncompressed tar ({exc})")
    return archive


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

    pins: list[str] = []
    compose_name = f"novafabric-compose-{version}.tar.gz"
    if compose_name not in listed:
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


def verify_airgap_dir(manifest_path: Path, directory: Path) -> AirgapReport:
    """Run every check on *directory*; raises ``DirectoryRefused`` for a bad ``--dir``."""
    rm = release_manifest()
    dir_fd = rm.open_directory(directory)
    try:
        try:
            manifest = rm.load_manifest(manifest_path)
        except rm.ManifestError as exc:
            return AirgapReport(base=rm.VerifyReport(malformed=str(exc)))
        report = AirgapReport(base=None, signature=check_manifest_signature(manifest))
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
    if report.exit_code() == 0:
        print(
            f"verified {len(base.verified)} artifact(s) and "
            f"{len(report.images_checked)} image(s) offline"
        )
    else:
        print("verification FAILED")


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
        report = verify_airgap_dir(args.manifest, args.dir)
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
