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

Experimental, offline, standard library only (issue #221, first slice). Not yet
called by any release workflow, and the manifest is **not signed** in this slice:
it detects a file that changed between the place the manifest was made and the
place it is checked, not a manifest replaced together with the files.

``generate`` reads a directory of release artifacts (wheel, sdist, Helm chart
``.tgz``, SBOM, ...) and writes a deterministic manifest: the version, the source
commit (and tag), each artifact's name, kind, size and SHA-256, and each
container image by digest. The output is canonical JSON (sorted keys, no
insignificant whitespace, ASCII only, one trailing newline) with no timestamp,
so the same inputs always give the same bytes, and so the same digest.

``verify`` reads a manifest and a directory of downloaded artifacts, recomputes
every size and SHA-256 and reports each problem by name. Image digests are
checked for form only: comparing them with a registry needs the network and is
not done here.

Usage:
    python3 scripts/release_manifest.py generate --dir dist/ --version 0.110.0 \\
        --git-sha <40-hex commit> [--tag v0.110.0] \\
        [--image ghcr.io/mskazemi/novafabric@sha256:<64-hex>] --out release-manifest.json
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
FORMAT_VERSION = 1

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
_SOURCE_KEYS_REQUIRED = {"git_sha"}
_SOURCE_KEYS_OPTIONAL = {"tag"}
_ARTIFACT_KEYS = {"name", "kind", "size", "sha256"}
_IMAGE_KEYS = {"repository", "digest"}


class ManifestError(Exception):
    """The manifest is not a well-formed release manifest of this format."""


class InputRefused(Exception):
    """``generate`` refused an input; the message names it."""


class NotRegularFile(Exception):
    """The path is a symlink, directory or special file at the moment it is opened."""


#: Open flags for reading an artifact: never follow a symlink in the last path
#: component (ELOOP instead), never block on a FIFO swapped in after the listing,
#: never leak the descriptor to a child process.
_OPEN_FLAGS = (
    os.O_RDONLY
    | getattr(os, "O_NOFOLLOW", 0)
    | getattr(os, "O_NONBLOCK", 0)
    | getattr(os, "O_CLOEXEC", 0)
)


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
    with os.fdopen(fd, "rb", closefd=True) as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise NotRegularFile(f"{path.name}: not a regular file")
        digest = hashlib.sha256()
        size = 0
        while chunk := handle.read(_CHUNK):
            digest.update(chunk)
            size += len(chunk)
    return size, digest.hexdigest()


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


def build_manifest(
    artifact_dir: Path,
    *,
    version: str,
    git_sha: str,
    tag: str | None,
    images: list[str],
    exclude: Path | None = None,
) -> dict[str, Any]:
    """Inventory *artifact_dir* (top level, regular files only) into a manifest dict.

    Fails closed: a symlink, a sub-directory, a special file or a name that is
    not a plain file name is refused rather than skipped, so the manifest is
    exactly the directory's content. *exclude* (a resolved path) is left out.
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

    try:
        dir_stat = os.lstat(artifact_dir)
    except OSError as exc:
        raise InputRefused(f"--dir {artifact_dir}: {exc.strerror or exc}") from exc
    if not stat.S_ISDIR(dir_stat.st_mode):
        raise InputRefused(f"--dir {artifact_dir} is not a directory")

    artifacts: list[dict[str, Any]] = []
    seen_folded: dict[str, str] = {}
    for entry_path in sorted(artifact_dir.iterdir(), key=lambda p: p.name):
        if exclude is not None and entry_path.resolve() == exclude:
            continue
        name = entry_path.name
        try:
            check_name(name)
        except ManifestError as exc:
            raise InputRefused(str(exc)) from exc
        mode = os.lstat(entry_path).st_mode
        if not stat.S_ISREG(mode):
            raise InputRefused(
                f"{name!r} is not a regular file (symlink, directory or special file); "
                "only regular files can be release artifacts"
            )
        folded = name.casefold()
        if folded in seen_folded:
            raise InputRefused(
                f"{name!r} and {seen_folded[folded]!r} differ only in case and would "
                "collide on a case-insensitive filesystem"
            )
        seen_folded[folded] = name
        try:
            size, digest = sha256_file(entry_path)
        except NotRegularFile as exc:
            raise InputRefused(
                f"{name!r} is not a regular file (symlink, directory or special file); "
                "only regular files can be release artifacts"
            ) from exc
        except OSError as exc:
            raise InputRefused(f"{name!r} cannot be read: {exc.strerror or exc}") from exc
        artifacts.append(
            {"name": name, "kind": artifact_kind(name), "size": size, "sha256": digest}
        )

    if not artifacts:
        raise InputRefused(f"--dir {artifact_dir} holds no artifacts")

    source: dict[str, str] = {"git_sha": git_sha}
    if tag is not None:
        source["tag"] = tag
    return {
        "kind": MANIFEST_KIND,
        "format_version": FORMAT_VERSION,
        "version": version,
        "source": source,
        "artifacts": artifacts,
        "images": [image_entries[key] for key in sorted(image_entries)],
    }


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

    top = _exact_keys(data, "manifest", _TOP_KEYS)
    if top["kind"] != MANIFEST_KIND:
        raise ManifestError(f"kind is {top['kind']!r}, expected {MANIFEST_KIND!r}")
    if type(top["format_version"]) is not int or top["format_version"] != FORMAT_VERSION:
        raise ManifestError(
            f"format_version {top['format_version']!r} is not supported "
            f"(this tool reads {FORMAT_VERSION})"
        )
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
        }


def verify_dir(manifest_path: Path, artifact_dir: Path) -> VerifyReport:
    """Check *artifact_dir* against the manifest at *manifest_path*."""
    report = VerifyReport()
    try:
        with manifest_path.open("rb") as handle:
            raw = handle.read(MAX_MANIFEST_BYTES + 1)
    except OSError as exc:
        report.malformed = f"cannot read manifest {manifest_path}: {exc.strerror or exc}"
        return report
    try:
        manifest = parse_manifest(raw)
    except ManifestError as exc:
        report.malformed = str(exc)
        return report

    manifest_resolved = manifest_path.resolve()
    listed: dict[str, dict[str, Any]] = {a["name"]: a for a in manifest["artifacts"]}
    for name in sorted(listed):
        expected = listed[name]
        path = artifact_dir / name
        try:
            mode = os.lstat(path).st_mode
        except FileNotFoundError:
            report.missing.append(name)
            continue
        except OSError as exc:
            report.mismatched.append(f"{name}: cannot be read ({exc.strerror or exc})")
            continue
        if not stat.S_ISREG(mode):
            report.mismatched.append(
                f"{name}: not a regular file (symlink, directory or special file)"
            )
            continue
        try:
            size, digest = sha256_file(path)
        except NotRegularFile:
            report.mismatched.append(
                f"{name}: not a regular file (symlink, directory or special file)"
            )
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

    for entry_path in sorted(artifact_dir.iterdir(), key=lambda p: p.name):
        if entry_path.name in listed:
            continue
        if entry_path.resolve() == manifest_resolved:
            continue
        report.extra.append(entry_path.name)

    report.images_unchecked = [f"{i['repository']}@{i['digest']}" for i in manifest["images"]]
    return report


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
        f"wrote {out}: {len(manifest['artifacts'])} artifact(s), {len(manifest['images'])} image(s)"
    )
    print(f"sha256 {hashlib.sha256(data).hexdigest()}  {out.name}")
    return EXIT_OK


def _cmd_verify(args: argparse.Namespace) -> int:
    artifact_dir: Path = args.dir
    if not artifact_dir.is_dir():
        print(f"error: --dir {artifact_dir} is not a directory", file=sys.stderr)
        return EXIT_USAGE
    report = verify_dir(args.manifest, artifact_dir)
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
