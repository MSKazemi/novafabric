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

"""Write and check a release manifest: one JSON file naming every release artifact.

Experimental, offline, standard library only (issue #221). The release check
(``.github/workflows/verify-release.yml``) writes the manifest after publication
and signs it; this script neither signs nor checks a signature, so on its own it
detects a file that changed after the manifest was made, not a manifest replaced
together with the files.

``generate`` reads a directory of release artifacts (wheel, sdist, Helm chart
``.tgz``, SBOM, ...) and writes a deterministic manifest: the version, the source
commit (and tag), each artifact's name, kind, size and SHA-256, and each
container image by digest; with ``--chart``, also each Helm chart's OCI
repository and digest, which makes it format version 2 (without one it stays
format version 1). The output is canonical JSON (sorted keys, no
insignificant whitespace, ASCII only, one trailing newline) with no timestamp,
so the same inputs always give the same bytes, and so the same digest. It reads
the directory the way ``verify`` does: opened once, every file opened relative
to that open directory without following a symlink, the type decided on the
open descriptor, at most ``MAX_ARTIFACTS`` entries and ``MAX_ARTIFACT_BYTES``
per file, and a file that changes while it is hashed is refused, so the size
and SHA-256 recorded are those of the bytes read.

``verify`` reads a manifest and a directory of downloaded artifacts, recomputes
every size and SHA-256 and reports each problem by name. The directory is
opened once and every artifact is opened relative to that open directory, so
the files hashed are the ones in the directory as it was when the check began,
even if its path is changed while the check runs. Image digests are checked
for form only: comparing them with a registry needs the network and is not
done here (``scripts/verify_airgap_release.py`` compares them with image
archives that sit in the directory). Chart digests are listed as not checked.

Usage:
    python3 scripts/release_manifest.py generate --dir dist/ --version 0.110.0 \\
        --git-sha <40-hex commit> [--tag v0.110.0] \\
        [--image ghcr.io/mskazemi/novafabric@sha256:<64-hex>] \\
        [--chart oci://ghcr.io/mskazemi/charts/novafabric@sha256:<64-hex>] \\
        --out release-manifest.json
    python3 scripts/release_manifest.py verify --manifest release-manifest.json \\
        --dir downloaded/ [--json]

Exit codes (``verify``): 0 verified, 1 an artifact differs (size, SHA-256, or not
a regular file), 3 the manifest is malformed or unreadable, 4 an artifact is
missing, 5 the directory holds a file the manifest does not list, 2 usage error.
When several kinds of problem occur, every one is reported and the exit code is
the first that applies in the order 3, 1, 4, 5.

Exit codes (``generate``): 0 written, 1 an input was refused (named on stderr),
2 usage error.
"""

from __future__ import annotations

import argparse
import errno
import hashlib
import json
import os
import re
import stat
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, NoReturn

MANIFEST_KIND = "novafabric-release-manifest"
#: Version 2 adds ``charts`` (the Helm chart's OCI digest). A manifest without a chart is
#: still written as version 1, byte for byte as before, so signed version-1 manifests stay valid.
SUPPORTED_FORMAT_VERSIONS = (1, 2)

EXIT_OK = 0
EXIT_MISMATCH = 1
EXIT_USAGE = 2
EXIT_MALFORMED = 3
EXIT_MISSING = 4
EXIT_EXTRA = 5

#: Generate: an input (file, name, directory) was refused.
EXIT_REFUSED = 1

#: A manifest larger than this is refused unread (it lists a handful of files).
MAX_MANIFEST_BYTES = 1 << 20

#: Generate: a directory with more entries than this is refused (a release has
#: a handful of artifacts; the bound keeps the listing and the manifest small).
MAX_ARTIFACTS = 1000

#: Generate: an artifact larger than this is refused (16 GiB, far above any
#: wheel, chart or image archive, so that a runaway or sparse file is not hashed
#: for hours).
MAX_ARTIFACT_BYTES = 16 << 30

_CHUNK = 1 << 20
_HEX40 = re.compile(r"^[0-9a-f]{40}$")
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
#: One path component, nothing that a shell, a URL or a filesystem treats
#: specially: no separator, no "..", no leading dot or dash, no control byte.
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,254}$")
#: X.Y.Z with an optional PEP 440 / SemVer suffix (rc1, .dev3, +local, -beta).
_VERSION = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+(?:[0-9A-Za-z.+-]*[0-9A-Za-z])?$")
#: registry/path@sha256:<64 hex>; lowercase, as OCI references are compared.
_IMAGE = re.compile(
    r"^([a-z0-9][a-z0-9._-]*(?::[0-9]+)?(?:/[a-z0-9][a-z0-9._-]*)+)@sha256:([0-9a-f]{64})$"
)

KINDS = ("wheel", "sdist", "helm-chart", "sbom", "file")

_TOP_KEYS = {"kind", "format_version", "version", "source", "artifacts", "images"}
_TOP_KEYS_V2 = _TOP_KEYS | {"charts"}
_SOURCE_KEYS_REQUIRED = {"git_sha"}
_SOURCE_KEYS_OPTIONAL = {"tag"}
_ARTIFACT_KEYS = {"name", "kind", "size", "sha256"}
_IMAGE_KEYS = {"repository", "digest"}
_CHART_KEYS = {"repository", "version", "digest"}


class ManifestError(Exception):
    """The manifest is not a well-formed release manifest of this format."""


class InputRefused(Exception):
    """``generate`` refused an input; the message names it."""


class NotRegularFile(Exception):
    """The path is a symlink, directory or special file at the moment it is opened."""


class DirectoryRefused(Exception):
    """The artifact directory is a symlink, not a directory, or cannot be opened."""


class UnsafePath(Exception):
    """A member path is absolute, empty, or has a '.', '..' or empty component."""


class ArtifactTooLarge(Exception):
    """The file is larger than the byte limit the caller set."""


class ChangedWhileRead(Exception):
    """The file's size or modification time changed while it was being hashed."""


#: Open flags for reading an artifact: never follow a symlink in the last path
#: component (ELOOP instead), never block on a FIFO swapped in after the listing,
#: never make a terminal device the controlling terminal, never leak the
#: descriptor to a child process.
_OPEN_FLAGS = (
    os.O_RDONLY
    | getattr(os, "O_NOFOLLOW", 0)
    | getattr(os, "O_NONBLOCK", 0)
    | getattr(os, "O_NOCTTY", 0)
    | getattr(os, "O_CLOEXEC", 0)
)


#: Open flags for a directory: it must be a directory, and a symlink in the
#: last path component is refused rather than followed.
_DIR_FLAGS = (
    os.O_RDONLY
    | getattr(os, "O_DIRECTORY", 0)
    | getattr(os, "O_NOFOLLOW", 0)
    | getattr(os, "O_CLOEXEC", 0)
)


def open_directory(path: Path) -> int:
    """Open the directory *path* once and return its descriptor.

    A symlink as the last component is refused, and the type is confirmed by
    ``fstat`` on the open descriptor. Every later read goes through this
    descriptor (:func:`open_beneath`), so renaming or replacing *path*, or a
    directory above it, after this call does not change what is read.
    Raises :class:`DirectoryRefused`.
    """
    if os.open not in os.supports_dir_fd or os.listdir not in os.supports_fd:
        raise DirectoryRefused(
            "this platform cannot open files relative to a directory descriptor; "
            "run the check on Linux or macOS"
        )
    try:
        fd = os.open(path, _DIR_FLAGS)
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR):
            raise DirectoryRefused(
                f"{path} is not a directory (a symlink to a directory is refused; "
                "pass the directory's real path)"
            ) from exc
        raise DirectoryRefused(f"{path}: {exc.strerror or exc}") from exc
    if not stat.S_ISDIR(os.fstat(fd).st_mode):
        os.close(fd)
        raise DirectoryRefused(f"{path} is not a directory")
    return fd


def member_parts(relpath: str) -> list[str]:
    """Split a ``/``-separated member path; refuse absolute paths and ``.``/``..``."""
    parts = relpath.split("/")
    if (
        not relpath
        or relpath.startswith("/")
        or "\x00" in relpath
        or "\\" in relpath
        or any(part in ("", ".", "..") for part in parts)
    ):
        raise UnsafePath(
            f"{relpath!r} is not a relative path of plain components "
            "(absolute paths, backslashes and '.', '..' or empty components are refused)"
        )
    return parts


def open_beneath(dir_fd: int, relpath: str) -> int:
    """Open the regular file *relpath* below the open directory *dir_fd* for reading.

    Each component is opened relative to the descriptor of the one before it
    with ``O_NOFOLLOW``, so a symlink at any level below *dir_fd* is refused
    (:class:`NotRegularFile`) and nothing outside *dir_fd* can be reached.
    :class:`UnsafePath` for an absolute path or a ``.``/``..`` component;
    ``OSError`` (``FileNotFoundError`` included) when it cannot be opened. The
    caller owns the returned descriptor; :func:`hash_fd` checks its type.
    """
    parts = member_parts(relpath)
    parent = dir_fd
    opened: list[int] = []
    try:
        for part in parts[:-1]:
            try:
                parent = os.open(part, _DIR_FLAGS, dir_fd=parent)
            except OSError as exc:
                if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                    raise NotRegularFile(
                        f"{relpath}: {part!r} is not a directory (symlinks are refused)"
                    ) from exc
                raise
            opened.append(parent)
        try:
            return os.open(parts[-1], _OPEN_FLAGS, dir_fd=parent)
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise NotRegularFile(f"{relpath}: is a symlink") from exc
            raise
    finally:
        for fd in opened:
            os.close(fd)


def hash_fd(
    fd: int, label: str, *, max_bytes: int | None = None, require_unchanged: bool = False
) -> tuple[int, str]:
    """(size, SHA-256 hex) of the open regular file *fd*, read in chunks; closes *fd*.

    The type is decided by ``fstat`` on the descriptor, which is the object
    actually hashed: anything but a regular file raises :class:`NotRegularFile`.
    With *max_bytes*, a file whose size or content is larger raises
    :class:`ArtifactTooLarge` (checked before reading and again while reading,
    so a growing file is caught). With *require_unchanged*, a file whose
    size, modification time, status-change time or identity (device, inode)
    differs before and after the read, or whose size differs from the bytes
    read, raises :class:`ChangedWhileRead`: the size and hash returned are then
    those of a file that held still while it was read. The status-change time
    catches a same-size rewrite whose modification time was set back, since
    setting it updates the status-change time.
    """
    try:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode):
            raise NotRegularFile(f"{label}: not a regular file")
        if max_bytes is not None and before.st_size > max_bytes:
            raise ArtifactTooLarge(
                f"{label}: {before.st_size} bytes, over the {max_bytes}-byte limit"
            )
    except BaseException:
        os.close(fd)
        raise
    with os.fdopen(fd, "rb", closefd=True) as handle:
        digest = hashlib.sha256()
        size = 0
        while chunk := handle.read(_CHUNK):
            size += len(chunk)
            if max_bytes is not None and size > max_bytes:
                raise ArtifactTooLarge(f"{label}: grew past the {max_bytes}-byte limit while read")
            digest.update(chunk)
        if require_unchanged:
            after = os.fstat(handle.fileno())
            if (
                after.st_size != before.st_size
                or after.st_mtime_ns != before.st_mtime_ns
                or after.st_ctime_ns != before.st_ctime_ns
                or (after.st_dev, after.st_ino) != (before.st_dev, before.st_ino)
                or size != before.st_size
            ):
                raise ChangedWhileRead(f"{label}: changed while it was being hashed")
    return size, digest.hexdigest()


def artifact_kind(name: str) -> str:
    """Classify an artifact by its file name (informational; never trusted for checks)."""
    lower = name.lower()
    if lower.endswith(".whl"):
        return "wheel"
    if lower.endswith(".tar.gz"):
        return "sdist"
    if lower.endswith(".tgz"):
        return "helm-chart"
    if "sbom" in lower or lower.endswith((".cdx.json", ".spdx.json", ".spdx")):
        return "sbom"
    return "file"


def canonical_bytes(manifest: dict[str, Any]) -> bytes:
    """The one byte form of *manifest*: sorted keys, compact, ASCII, trailing newline."""
    text = json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return (text + "\n").encode("ascii")


def sha256_file(path: Path) -> tuple[int, str]:
    """(size, SHA-256 hex) of the regular file at *path*, read in chunks.

    The earlier ``lstat`` check is advisory only: the file could be swapped for
    a symlink or special file between that check and the read. So the open
    itself refuses a symlink (``O_NOFOLLOW``), and the type is decided by
    ``fstat`` on the open descriptor, which is the object actually hashed.
    Raises :class:`NotRegularFile` for anything but a regular file, and
    ``OSError`` (``FileNotFoundError`` included) when it cannot be opened.
    """
    try:
        fd = os.open(path, _OPEN_FLAGS)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise NotRegularFile(f"{path.name}: is a symlink") from exc
        raise
    return hash_fd(fd, path.name)


def check_name(name: object) -> str:
    """Return *name* if it is a safe single-component artifact name, else raise."""
    if not isinstance(name, str) or not _NAME.fullmatch(name):
        raise ManifestError(
            f"artifact name {name!r} is not a plain file name "
            "(letters, digits, '.', '_', '+', '-'; no path separator, "
            "no leading dot or dash, at most 255 characters)"
        )
    return name


def parse_image(reference: str) -> dict[str, str]:
    """Split ``repository@sha256:<hex>`` into its parts; a tag-only reference is refused."""
    match = _IMAGE.fullmatch(reference)
    if not match:
        raise ValueError(
            f"image {reference!r} is not a lowercase 'registry/repository@sha256:<64 hex>' "
            "reference (a tag such as ':0.110.0' is mutable and is not accepted)"
        )
    return {"repository": match.group(1), "digest": f"sha256:{match.group(2)}"}


# --------------------------------------------------------------------------- generate


def _refused_type(name: str) -> InputRefused:
    return InputRefused(
        f"{name!r} is not a regular file (symlink, directory or special file); "
        "only regular files can be release artifacts"
    )


def list_artifact_names(dir_fd: int) -> list[str]:
    """Names in the open directory *dir_fd*, sorted; at most :data:`MAX_ARTIFACTS`.

    The listing stops reading as soon as the limit is passed. A name that is
    not a plain file name, or two names that differ only in case, are refused.
    """
    names: list[str] = []
    with os.scandir(dir_fd) as entries:
        for entry in entries:
            if len(names) >= MAX_ARTIFACTS:
                raise InputRefused(f"--dir holds more than {MAX_ARTIFACTS} entries")
            names.append(entry.name)
    names.sort()
    seen_folded: dict[str, str] = {}
    for name in names:
        try:
            check_name(name)
        except ManifestError as exc:
            raise InputRefused(str(exc)) from exc
        folded = name.casefold()
        if folded in seen_folded:
            raise InputRefused(
                f"{name!r} and {seen_folded[folded]!r} differ only in case and would "
                "collide on a case-insensitive filesystem"
            )
        seen_folded[folded] = name
    return names


def hash_artifact(dir_fd: int, name: str) -> tuple[int, str]:
    """(size, SHA-256) of the regular file *name* directly in the open directory *dir_fd*.

    The ``lstat`` through *dir_fd* only refuses early, so that a device or FIFO
    is never opened; the decision is made on the open descriptor
    (:func:`open_beneath` refuses a symlink, :func:`hash_fd` anything but a
    regular file). The file must be at most :data:`MAX_ARTIFACT_BYTES` and must
    not change while it is read. Raises :class:`InputRefused` naming the file.
    """
    try:
        listed = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
    except OSError as exc:
        raise InputRefused(f"{name!r} cannot be read: {exc.strerror or exc}") from exc
    if not stat.S_ISREG(listed.st_mode):
        raise _refused_type(name)
    try:
        fd = open_beneath(dir_fd, name)
        return hash_fd(fd, name, max_bytes=MAX_ARTIFACT_BYTES, require_unchanged=True)
    except (NotRegularFile, UnsafePath) as exc:
        raise _refused_type(name) from exc
    except ArtifactTooLarge as exc:
        raise InputRefused(f"{exc}; a release artifact this large is refused") from exc
    except ChangedWhileRead as exc:
        raise InputRefused(f"{exc}; run generate after the build has finished writing") from exc
    except OSError as exc:
        raise InputRefused(f"{name!r} cannot be read: {exc.strerror or exc}") from exc


def build_manifest(
    artifact_dir: Path,
    *,
    version: str,
    git_sha: str,
    tag: str | None,
    images: list[str],
    charts: list[str] | None = None,
) -> dict[str, Any]:
    """Inventory *artifact_dir* (top level, regular files only) into a manifest dict.

    Fails closed: a symlink, a sub-directory, a special file or a name that is
    not a plain file name is refused rather than skipped, so the manifest is
    exactly the directory's content. The directory is opened once
    (:func:`open_directory`, a symlink as *artifact_dir* is refused) and listed
    and read through that descriptor only, as ``verify`` reads it, so renaming
    or replacing *artifact_dir* or a directory above it while this runs does not
    change what is inventoried.
    """
    if not _VERSION.fullmatch(version):
        raise InputRefused(f"--version {version!r} is not an X.Y.Z release version")
    if not _HEX40.fullmatch(git_sha):
        raise InputRefused(f"--git-sha {git_sha!r} is not a full 40-character lowercase commit SHA")
    if tag is not None and tag != f"v{version}":
        raise InputRefused(f"--tag {tag!r} does not match --version (expected 'v{version}')")

    image_entries: dict[str, dict[str, str]] = {}
    for reference in images:
        try:
            entry = parse_image(reference)
        except ValueError as exc:
            raise InputRefused(str(exc)) from exc
        key = f"{entry['repository']}@{entry['digest']}"
        if key in image_entries:
            raise InputRefused(f"image {reference!r} is given twice")
        image_entries[key] = entry

    chart_entries: dict[str, dict[str, str]] = {}
    for reference in charts or []:
        try:
            parsed = parse_image(reference.removeprefix("oci://"))
        except ValueError as exc:
            raise InputRefused(f"chart {exc}") from exc
        if parsed["repository"] in chart_entries:
            raise InputRefused(f"chart {reference!r}: its repository is given twice")
        chart_entries[parsed["repository"]] = {**parsed, "version": version}

    try:
        dir_fd = open_directory(artifact_dir)
    except DirectoryRefused as exc:
        raise InputRefused(f"--dir {exc}") from exc
    try:
        artifacts: list[dict[str, Any]] = []
        for name in list_artifact_names(dir_fd):
            size, digest = hash_artifact(dir_fd, name)
            artifacts.append(
                {"name": name, "kind": artifact_kind(name), "size": size, "sha256": digest}
            )
    finally:
        os.close(dir_fd)

    if not artifacts:
        raise InputRefused(f"--dir {artifact_dir} holds no artifacts")

    source: dict[str, str] = {"git_sha": git_sha}
    if tag is not None:
        source["tag"] = tag
    manifest: dict[str, Any] = {
        "kind": MANIFEST_KIND,
        "format_version": 1,
        "version": version,
        "source": source,
        "artifacts": artifacts,
        "images": [image_entries[key] for key in sorted(image_entries)],
    }
    if chart_entries:
        manifest["format_version"] = 2
        manifest["charts"] = [chart_entries[key] for key in sorted(chart_entries)]
    return manifest


# --------------------------------------------------------------------------- parse


def _reject_constant(value: str) -> NoReturn:
    raise ManifestError(f"non-finite number {value} is not allowed")


def _no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ManifestError(f"duplicate key {key!r}")
        result[key] = value
    return result


def _exact_keys(
    obj: object, where: str, required: set[str], optional: frozenset[str] | set[str] = frozenset()
) -> dict[str, Any]:
    if not isinstance(obj, dict):
        raise ManifestError(f"{where} must be a JSON object")
    missing = required - obj.keys()
    unknown = obj.keys() - required - set(optional)
    if missing:
        raise ManifestError(f"{where} lacks {sorted(missing)}")
    if unknown:
        raise ManifestError(f"{where} has unknown keys {sorted(unknown)}")
    return obj


def parse_manifest(raw: bytes) -> dict[str, Any]:
    """Parse and validate manifest bytes; raise :class:`ManifestError` on any defect.

    The bytes must be the canonical form :func:`canonical_bytes` writes, so a
    manifest has exactly one encoding (what a later signature will cover).
    """
    if len(raw) > MAX_MANIFEST_BYTES:
        raise ManifestError(f"manifest is larger than {MAX_MANIFEST_BYTES} bytes")
    try:
        text = raw.decode("ascii")
    except UnicodeDecodeError as exc:
        raise ManifestError("manifest is not ASCII JSON") from exc
    try:
        data = json.loads(
            text, object_pairs_hook=_no_duplicate_keys, parse_constant=_reject_constant
        )
    except json.JSONDecodeError as exc:
        raise ManifestError(f"manifest is not valid JSON: {exc.msg} (line {exc.lineno})") from exc
    except RecursionError as exc:
        raise ManifestError("manifest is nested too deeply") from exc

    fmt = data.get("format_version") if isinstance(data, dict) else None
    if type(fmt) is not int or fmt not in SUPPORTED_FORMAT_VERSIONS:
        raise ManifestError(
            f"format_version {fmt!r} is not supported "
            f"(this tool reads {', '.join(map(str, SUPPORTED_FORMAT_VERSIONS))})"
        )
    # Version 1 has no charts; version 2 exists only to carry them.
    top = _exact_keys(data, "manifest", _TOP_KEYS_V2 if fmt == 2 else _TOP_KEYS)
    if top["kind"] != MANIFEST_KIND:
        raise ManifestError(f"kind is {top['kind']!r}, expected {MANIFEST_KIND!r}")
    if not isinstance(top["version"], str) or not _VERSION.fullmatch(top["version"]):
        raise ManifestError(f"version {top['version']!r} is not an X.Y.Z release version")

    source = _exact_keys(top["source"], "source", _SOURCE_KEYS_REQUIRED, _SOURCE_KEYS_OPTIONAL)
    if not isinstance(source["git_sha"], str) or not _HEX40.fullmatch(source["git_sha"]):
        raise ManifestError("source.git_sha is not a 40-character lowercase commit SHA")
    if "tag" in source and source["tag"] != f"v{top['version']}":
        raise ManifestError(
            f"source.tag {source['tag']!r} does not match version {top['version']!r}"
        )

    artifacts = top["artifacts"]
    if not isinstance(artifacts, list) or not artifacts:
        raise ManifestError("artifacts must be a non-empty list")
    folded: set[str] = set()
    for index, item in enumerate(artifacts):
        where = f"artifacts[{index}]"
        art = _exact_keys(item, where, _ARTIFACT_KEYS)
        name = check_name(art["name"])
        if name.casefold() in folded:
            raise ManifestError(f"{where}: artifact {name!r} is listed twice (case-insensitively)")
        folded.add(name.casefold())
        if art["kind"] not in KINDS:
            raise ManifestError(f"{where}: kind {art['kind']!r} is not one of {list(KINDS)}")
        if type(art["size"]) is not int or art["size"] < 0:
            raise ManifestError(f"{where}: size must be a non-negative integer")
        if not isinstance(art["sha256"], str) or not _HEX64.fullmatch(art["sha256"]):
            raise ManifestError(f"{where}: sha256 is not 64 lowercase hex characters")

    images = top["images"]
    if not isinstance(images, list):
        raise ManifestError("images must be a list")
    for index, item in enumerate(images):
        image = _exact_keys(item, f"images[{index}]", _IMAGE_KEYS)
        if not isinstance(image["repository"], str) or not isinstance(image["digest"], str):
            raise ManifestError(f"images[{index}] fields must be strings")
        reference = f"{image['repository']}@{image['digest']}"
        try:
            parse_image(reference)
        except ValueError as exc:
            raise ManifestError(f"images[{index}]: {exc}") from exc

    if fmt == 2:
        charts = top["charts"]
        if not isinstance(charts, list) or not charts:
            raise ManifestError("charts must be a non-empty list in format_version 2")
        repositories: set[str] = set()
        for index, item in enumerate(charts):
            chart = _exact_keys(item, f"charts[{index}]", _CHART_KEYS)
            if not all(isinstance(chart[k], str) for k in _CHART_KEYS):
                raise ManifestError(f"charts[{index}] fields must be strings")
            try:
                parse_image(f"{chart['repository']}@{chart['digest']}")
            except ValueError as exc:
                raise ManifestError(f"charts[{index}]: {exc}") from exc
            if chart["version"] != top["version"]:
                raise ManifestError(
                    f"charts[{index}]: version {chart['version']!r} is not the release "
                    f"version {top['version']!r}"
                )
            if chart["repository"] in repositories:
                raise ManifestError(f"charts[{index}]: repository is listed twice")
            repositories.add(chart["repository"])

    if canonical_bytes(top) != raw:
        raise ManifestError(
            "manifest is not in canonical form (sorted keys, compact separators, "
            "ASCII, one trailing newline); regenerate it rather than editing it"
        )
    return top


# --------------------------------------------------------------------------- verify


@dataclass
class VerifyReport:
    verified: list[str] = field(default_factory=list)
    mismatched: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    extra: list[str] = field(default_factory=list)
    malformed: str | None = None
    images_unchecked: list[str] = field(default_factory=list)
    charts_unchecked: list[str] = field(default_factory=list)

    def exit_code(self) -> int:
        if self.malformed is not None:
            return EXIT_MALFORMED
        if self.mismatched:
            return EXIT_MISMATCH
        if self.missing:
            return EXIT_MISSING
        if self.extra:
            return EXIT_EXTRA
        return EXIT_OK

    def as_dict(self) -> dict[str, Any]:
        return {
            "exit_code": self.exit_code(),
            "verified": self.verified,
            "mismatched": self.mismatched,
            "missing": self.missing,
            "extra": self.extra,
            "malformed": self.malformed,
            "images_not_checked_offline": self.images_unchecked,
            "charts_not_checked_offline": self.charts_unchecked,
        }


@dataclass(frozen=True)
class LoadedManifest:
    """A parsed manifest, its exact bytes, and the identity of the file it came from."""

    raw: bytes
    data: dict[str, Any]
    #: (st_dev, st_ino) of the manifest file, so a copy of the manifest inside
    #: the artifact directory is not reported as an extra file.
    identity: tuple[int, int]


def load_manifest(manifest_path: Path) -> LoadedManifest:
    """Read (bounded) and validate the manifest; :class:`ManifestError` on any defect."""
    try:
        with manifest_path.open("rb") as handle:
            st = os.fstat(handle.fileno())
            raw = handle.read(MAX_MANIFEST_BYTES + 1)
    except OSError as exc:
        raise ManifestError(f"cannot read manifest {manifest_path}: {exc.strerror or exc}") from exc
    return LoadedManifest(raw=raw, data=parse_manifest(raw), identity=(st.st_dev, st.st_ino))


def verify_artifacts(manifest: LoadedManifest, dir_fd: int) -> VerifyReport:
    """Check the directory open as *dir_fd* against *manifest*.

    Every artifact is opened relative to *dir_fd* (:func:`open_beneath`) and
    the listing comes from the same descriptor, so the whole check sees one
    directory, whatever happens to its path meanwhile.
    """
    report = VerifyReport()
    listed: dict[str, dict[str, Any]] = {a["name"]: a for a in manifest.data["artifacts"]}
    for name in sorted(listed):
        expected = listed[name]
        try:
            size, digest = hash_fd(open_beneath(dir_fd, name), name)
        except NotRegularFile:
            report.mismatched.append(
                f"{name}: not a regular file (symlink, directory or special file)"
            )
            continue
        except UnsafePath as exc:  # parse_manifest already refuses these; kept fail-closed
            report.mismatched.append(str(exc))
            continue
        except FileNotFoundError:
            report.missing.append(name)
            continue
        except OSError as exc:
            report.mismatched.append(f"{name}: cannot be read ({exc.strerror or exc})")
            continue
        if size != expected["size"] or digest != expected["sha256"]:
            report.mismatched.append(
                f"{name}: expected size {expected['size']} sha256 {expected['sha256']}, "
                f"found size {size} sha256 {digest}"
            )
            continue
        report.verified.append(name)

    for entry in sorted(os.listdir(dir_fd)):
        if entry in listed:
            continue
        try:
            st = os.stat(entry, dir_fd=dir_fd)
        except OSError:
            st = None
        if st is not None and (st.st_dev, st.st_ino) == manifest.identity:
            continue  # the manifest itself, downloaded next to the artifacts
        report.extra.append(entry)

    report.images_unchecked = [f"{i['repository']}@{i['digest']}" for i in manifest.data["images"]]
    report.charts_unchecked = [
        f"oci://{c['repository']}:{c['version']}@{c['digest']}"
        for c in manifest.data.get("charts", [])
    ]
    return report


def verify_dir(manifest_path: Path, artifact_dir: Path) -> VerifyReport:
    """Check *artifact_dir* against the manifest at *manifest_path*.

    The directory is opened once (:func:`open_directory`); raises
    :class:`DirectoryRefused` when it is a symlink, not a directory or unreadable.
    """
    dir_fd = open_directory(artifact_dir)
    try:
        try:
            manifest = load_manifest(manifest_path)
        except ManifestError as exc:
            return VerifyReport(malformed=str(exc))
        return verify_artifacts(manifest, dir_fd)
    finally:
        os.close(dir_fd)


# --------------------------------------------------------------------------- CLI


def _cmd_generate(args: argparse.Namespace) -> int:
    out: Path = args.out
    artifact_dir: Path = args.dir
    out_resolved = out.resolve()
    dir_resolved = artifact_dir.resolve()
    if out_resolved.parent == dir_resolved:
        print(
            f"error: --out {out} is inside --dir; write the manifest elsewhere so it does "
            "not inventory itself",
            file=sys.stderr,
        )
        return EXIT_USAGE
    try:
        manifest = build_manifest(
            artifact_dir,
            version=args.version,
            git_sha=args.git_sha,
            tag=args.tag,
            images=args.image or [],
            charts=args.chart or [],
        )
    except InputRefused as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return EXIT_REFUSED
    data = canonical_bytes(manifest)
    tmp = out.with_name(out.name + ".tmp")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, out)
    except OSError as exc:
        tmp.unlink(missing_ok=True)
        print(f"error: cannot write {out}: {exc.strerror or exc}", file=sys.stderr)
        return EXIT_REFUSED
    print(
        f"wrote {out}: {len(manifest['artifacts'])} artifact(s), "
        f"{len(manifest['images'])} image(s), {len(manifest.get('charts', []))} chart(s)"
    )
    print(f"sha256 {hashlib.sha256(data).hexdigest()}  {out.name}")
    return EXIT_OK


def _cmd_verify(args: argparse.Namespace) -> int:
    artifact_dir: Path = args.dir
    try:
        report = verify_dir(args.manifest, artifact_dir)
    except DirectoryRefused as exc:
        print(f"error: --dir {exc}", file=sys.stderr)
        return EXIT_USAGE
    if args.json:
        print(json.dumps(report.as_dict(), indent=2, sort_keys=True))
        return report.exit_code()
    if report.malformed is not None:
        print(f"MALFORMED manifest: {report.malformed}")
    for name in report.verified:
        print(f"ok        {name}")
    for line in report.mismatched:
        print(f"MISMATCH  {line}")
    for name in report.missing:
        print(f"MISSING   {name}")
    for name in report.extra:
        print(f"EXTRA     {name} (not listed in the manifest)")
    for reference in report.images_unchecked:
        print(f"not checked offline: image {reference}")
    for reference in report.charts_unchecked:
        print(f"not checked offline: chart {reference}")
    code = report.exit_code()
    if code == EXIT_OK:
        print(f"verified {len(report.verified)} artifact(s) against the manifest")
    else:
        print("verification FAILED")
    return code


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="release_manifest.py",
        description="Write or check an (unsigned, experimental) NovaFabric release manifest.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    gen = sub.add_parser("generate", help="inventory a directory of release artifacts")
    gen.add_argument(
        "--dir", required=True, type=Path, help="directory holding the release artifacts"
    )
    gen.add_argument("--version", required=True, help="release version, e.g. 0.110.0")
    gen.add_argument("--git-sha", required=True, help="full 40-character source commit SHA")
    gen.add_argument("--tag", help="release tag; must be v<version>")
    gen.add_argument(
        "--image",
        action="append",
        help="container image by digest, registry/repository@sha256:<hex> (repeatable)",
    )
    gen.add_argument(
        "--chart",
        action="append",
        metavar="REPO@sha256:DIGEST",
        help="the Helm chart's OCI repository and digest (oci:// optional), as helm pull "
        "printed it; repeatable. Its version is --version. Writes format_version 2",
    )
    gen.add_argument(
        "--out", required=True, type=Path, help="manifest file to write (outside --dir)"
    )
    gen.set_defaults(func=_cmd_generate)

    ver = sub.add_parser("verify", help="check downloaded artifacts against a manifest")
    ver.add_argument("--manifest", required=True, type=Path)
    ver.add_argument(
        "--dir", required=True, type=Path, help="directory holding the downloaded artifacts"
    )
    ver.add_argument("--json", action="store_true", help="print a machine-readable report")
    ver.set_defaults(func=_cmd_verify)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    result: int = args.func(args)
    return result


if __name__ == "__main__":
    sys.exit(main())
