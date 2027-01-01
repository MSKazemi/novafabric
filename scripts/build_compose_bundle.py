#!/usr/bin/env python3
"""Build or check a version-pinned single-host Docker Compose release bundle.

The bundle is a deterministic ``.tar.gz`` holding one directory,
``novafabric-compose-<version>/``, with:

* ``compose.yaml`` — rendered from ``deploy/docker/release/compose.yaml``;
  every ``image:`` is pinned as ``name:tag@sha256:<digest>``;
* ``env.example`` — the variables the stack reads, with no credentials;
* ``README.md`` — install, verify, upgrade and rollback steps;
* ``compose_preflight.py`` — the read-only host and configuration preflight,
  copied unchanged from ``scripts/`` (mode 0755);
* ``bundle.json`` — the version and the pinned image references;
* ``SHA256SUMS`` — ``sha256sum -c`` format, over every other file.

Digests are never fetched. A template image may carry its own digest
(``postgres:16-alpine@sha256:...``, committed and bumped by Dependabot); every
other image needs one passed with ``--digest NAME=sha256:<64 hex>`` or
``--digests-file`` (one ``NAME=sha256:...`` per line). A digest passed for an
image the template already pins replaces the template's. The script makes no
network calls and runs no Docker command. A build with an image that has no
digest fails.

Deterministic output: members sorted, fixed mtime (``SOURCE_DATE_EPOCH`` when
set, else 0), uid/gid 0, no user/group names, fixed modes, and a gzip header
without file name or timestamp. Two builds from the same inputs are
byte-identical.

``check`` re-reads a bundle and exits 1 when a member is missing, unexpected
or not a regular file, the archive exceeds its size or member-count limits
(a gzip bomb is refused before it is unpacked), a ``SHA256SUMS`` line does
not match, an image is not
pinned by tag and digest (or the service is built from source), a port is
published on anything but 127.0.0.1, a credential in ``compose.yaml`` is not a
required ``${VAR:?...}`` reference, or ``env.example`` carries a credential
value. ``build`` runs the same check on its output before writing it.

Standard library only. Usage::

    python3 scripts/build_compose_bundle.py build --version 0.110.0 \\
        --digest ghcr.io/mskazemi/novafabric=sha256:<64 hex> \\
        --digest postgres=sha256:<64 hex> \\
        --out dist/
    python3 scripts/build_compose_bundle.py check dist/novafabric-compose-0.110.0.tar.gz
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import os
import re
import sys
import tarfile
import zlib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
TEMPLATE_DIR = REPO_ROOT / "deploy" / "docker" / "release"

BUNDLE_SCHEMA = "novafabric-compose-bundle/0.1"
COMPOSE_NAME = "compose.yaml"
ENV_NAME = "env.example"
README_NAME = "README.md"
INFO_NAME = "bundle.json"
SUMS_NAME = "SHA256SUMS"
PREFLIGHT_NAME = "compose_preflight.py"
PREFLIGHT_SOURCE = REPO_ROOT / "scripts" / PREFLIGHT_NAME
TEMPLATE_FILES = (COMPOSE_NAME, ENV_NAME, README_NAME)
BUNDLE_FILES = frozenset(
    {COMPOSE_NAME, ENV_NAME, README_NAME, INFO_NAME, SUMS_NAME, PREFLIGHT_NAME}
)
#: Bundle members packed executable; every other member is 0644.
EXECUTABLE_FILES = frozenset({PREFLIGHT_NAME})
TEMPLATE_NOTE = "#@"

# Limits for `check` on an untrusted archive. A real bundle is six files of a
# few KB to ~50 KB each; these bounds are far above that and far below harm.
MAX_ARCHIVE_BYTES = 8 * 1024 * 1024
MAX_DECOMPRESSED_BYTES = 8 * 1024 * 1024
MAX_MEMBER_BYTES = 1024 * 1024
MAX_MEMBERS = 64

_VERSION_RE = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+(?:[-+][0-9A-Za-z.-]+)?$")
_DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._/-]*$")
_TAG_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$")
_IMAGE_LINE_RE = re.compile(r"^(?P<indent>\s*)image:\s*(?P<ref>\S+)\s*$")
#: Any line that sets an ``image`` key, in any YAML form (quoted key, list item, flow
#: style, trailing comment). A line this matches and ``_IMAGE_LINE_RE`` does not is
#: refused: it would otherwise go unpinned and unchecked.
_ANY_IMAGE_KEY_RE = re.compile(r"""^\s*(?:-\s*)?["']?image["']?\s*:|[{,]\s*["']?image["']?\s*:""")
_BUILD_LINE_RE = re.compile(r"^\s*build:")
_PINNED_REF_RE = re.compile(
    r"^(?P<name>[a-z0-9][a-z0-9._/-]*):(?P<tag>[A-Za-z0-9_][A-Za-z0-9_.-]{0,127})"
    r"@sha256:[0-9a-f]{64}$"
)
_PLACEHOLDER_RE = re.compile(r"@[A-Z][A-Z0-9_]*@")
_SECRET_NAME_RE = re.compile(
    r"PASSWORD|PASSWD|SECRET|TOKEN|API_?KEY|PRIVATE_?KEY|CREDENTIAL", re.IGNORECASE
)
_REQUIRED_REF_RE = re.compile(r"\$\{[A-Za-z_][A-Za-z0-9_]*:\?[^}]*\}")
_REQUIRED = "${REQUIRED}"
_KEY_VALUE_RE = re.compile(r"^\s*-?\s*(?P<key>[A-Za-z_][A-Za-z0-9_]*)\s*[:=]\s*(?P<value>.*)$")
_USERINFO_RE = re.compile(r"[a-z][a-z0-9+.-]*://[^:/@\s]+:(?P<password>[^@\s]*)@", re.I)
_ENV_ASSIGN_RE = re.compile(r"^\s*(?:export\s+)?(?P<key>[A-Za-z_][A-Za-z0-9_]*)\s*=(?P<value>.*)$")
_LIST_ITEM_RE = re.compile(r"^(?P<indent>\s*)-\s*(?P<value>.*?)\s*$")
_PORTS_KEY_RE = re.compile(r"""^\s*(?:-\s+)?["']?ports["']?\s*:(?P<rest>.*)$""")
_FLOW_PORTS_RE = re.compile(r"""[{,]\s*["']?ports["']?\s*:""")


class BundleError(Exception):
    """The bundle cannot be built, or a built bundle fails its check."""


@dataclass(frozen=True)
class Bundle:
    """A built bundle: its archive bytes and the name of its top directory."""

    version: str
    top: str
    data: bytes

    @property
    def file_name(self) -> str:
        return f"{self.top}.tar.gz"


# ── Inputs ───────────────────────────────────────────────────────────────────


def validate_version(version: str) -> str:
    if not _VERSION_RE.match(version):
        raise BundleError(
            f"version {version!r} is not X.Y.Z (no leading 'v': image tags carry none)"
        )
    return version


def parse_digest(spec: str) -> tuple[str, str]:
    """``NAME=sha256:<hex>`` -> (NAME, digest)."""
    name, sep, digest = spec.strip().partition("=")
    name, digest = name.strip(), digest.strip()
    if not sep or not _NAME_RE.match(name):
        raise BundleError(f"digest {spec!r} is not NAME=sha256:<64 hex>")
    if not _DIGEST_RE.match(digest):
        raise BundleError(f"digest for {name} is not sha256:<64 lowercase hex>")
    return name, digest


def read_digests_file(path: Path) -> list[tuple[str, str]]:
    pairs = []
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith("#"):
            pairs.append(parse_digest(stripped))
    return pairs


def collect_digests(pairs: list[tuple[str, str]]) -> dict[str, str]:
    digests: dict[str, str] = {}
    for name, digest in pairs:
        if name in digests and digests[name] != digest:
            raise BundleError(f"two different digests given for {name}")
        digests[name] = digest
    return digests


# ── Rendering ────────────────────────────────────────────────────────────────


def _split_ref(ref: str) -> tuple[str, str, str | None]:
    """``name:tag[@sha256:hex]`` -> (name, tag, digest or None).

    Refuses a variable, no tag, or a malformed digest.
    """
    if "$" in ref:
        raise BundleError(f"template image {ref!r} must be a literal name:tag")
    ref, at, digest = ref.partition("@")
    if at and not _DIGEST_RE.match(digest):
        raise BundleError(f"template image {ref!r} has a malformed digest")
    name, sep, tag = ref.rpartition(":")
    if not sep or "/" in tag or not _NAME_RE.match(name) or not _TAG_RE.match(tag):
        raise BundleError(f"template image {ref!r} has no tag")
    return name, tag, digest if at else None


def render_compose(
    template: str, version: str, digests: Mapping[str, str]
) -> tuple[str, list[str]]:
    """Substitute the version and pin every image. Returns (text, pinned refs).

    Lines starting with ``#@`` are template-only notes and are dropped.
    """
    text = template.replace("@VERSION@", version)
    pinned: list[str] = []
    used: set[str] = set()
    lines = []
    for line in text.splitlines():
        if line.startswith(TEMPLATE_NOTE):
            continue
        match = _IMAGE_LINE_RE.match(line)
        if match is None and not line.lstrip().startswith("#") and _ANY_IMAGE_KEY_RE.search(line):
            raise BundleError(
                f"template image line not in the form 'image: <ref>' (no comment, "
                f"quotes or list/flow syntax): {line.strip()!r}"
            )
        if match:
            name, tag, template_digest = _split_ref(match.group("ref"))
            if tag == "latest":
                raise BundleError(f"image {name} uses the moving tag 'latest'")
            digest = digests.get(name, template_digest)
            if digest is None:
                raise BundleError(
                    f"unpinned image: no digest given for {name} "
                    f"(pass --digest {name}=sha256:<64 hex>)"
                )
            used.add(name)
            ref = f"{name}:{tag}@{digest}"
            pinned.append(ref)
            line = f"{match.group('indent')}image: {ref}"
        lines.append(line)
    unknown = sorted(set(digests) - used)
    if unknown:
        raise BundleError(f"digest given for an image the template does not use: {unknown}")
    if not pinned:
        raise BundleError("the compose template declares no image")
    return "\n".join(lines) + "\n", pinned


def render_readme(template: str, version: str, pinned: list[str]) -> str:
    images = "\n".join(f"- `{ref}`" for ref in pinned)
    return template.replace("@VERSION@", version).replace("@IMAGES@", images)


def bundle_info(version: str, pinned: list[str]) -> str:
    info = {
        "schema": BUNDLE_SCHEMA,
        "version": version,
        "images": sorted(pinned),
        "files": sorted(BUNDLE_FILES),
    }
    return json.dumps(info, indent=2, sort_keys=True) + "\n"


def sha256sums(files: Mapping[str, bytes]) -> str:
    return "".join(
        f"{hashlib.sha256(files[name]).hexdigest()}  {name}\n"
        for name in sorted(files)
        if name != SUMS_NAME
    )


def source_date_epoch() -> int:
    raw = os.environ.get("SOURCE_DATE_EPOCH", "").strip()
    if not raw:
        return 0
    if not raw.isdigit():
        raise BundleError("SOURCE_DATE_EPOCH must be a non-negative integer")
    return int(raw)


def pack(top: str, files: Mapping[str, bytes], mtime: int) -> bytes:
    """A deterministic tar.gz: sorted members, fixed metadata, bare gzip header."""
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.PAX_FORMAT) as tar:
        directory = tarfile.TarInfo(top)
        directory.type = tarfile.DIRTYPE
        directory.mode = 0o755
        directory.mtime = mtime
        tar.addfile(directory)
        for name in sorted(files):
            info = tarfile.TarInfo(f"{top}/{name}")
            info.size = len(files[name])
            info.mode = 0o755 if name in EXECUTABLE_FILES else 0o644
            info.mtime = mtime
            tar.addfile(info, io.BytesIO(files[name]))
    out = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=out, mtime=0, compresslevel=9) as gz:
        gz.write(raw.getvalue())
    return out.getvalue()


def build(
    version: str,
    digests: Mapping[str, str],
    template_dir: Path = TEMPLATE_DIR,
    mtime: int | None = None,
    preflight: Path = PREFLIGHT_SOURCE,
) -> Bundle:
    version = validate_version(version)
    templates = {name: (template_dir / name).read_text(encoding="utf-8") for name in TEMPLATE_FILES}
    compose, pinned = render_compose(templates[COMPOSE_NAME], version, digests)
    files = {
        COMPOSE_NAME: compose.encode(),
        ENV_NAME: templates[ENV_NAME].encode(),
        README_NAME: render_readme(templates[README_NAME], version, pinned).encode(),
        INFO_NAME: bundle_info(version, pinned).encode(),
        PREFLIGHT_NAME: preflight.read_bytes(),
    }
    files[SUMS_NAME] = sha256sums(files).encode()
    top = f"novafabric-compose-{version}"
    problems = check_files(files)
    if problems:
        raise BundleError("built bundle fails its own check:\n  " + "\n  ".join(problems))
    data = pack(top, files, source_date_epoch() if mtime is None else mtime)
    return Bundle(version=version, top=top, data=data)


# ── Checking ─────────────────────────────────────────────────────────────────


def _collapse(text: str) -> str:
    return _REQUIRED_REF_RE.sub(_REQUIRED, text)


def _unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    return value


def check_compose(text: str) -> list[str]:
    problems: list[str] = []
    images = 0
    ports_indent: int | None = None
    for number, line in enumerate(text.splitlines(), start=1):
        where = f"{COMPOSE_NAME}:{number}"
        if line.lstrip().startswith("#") or not line.strip():
            continue
        indent = len(line) - len(line.lstrip())

        # Port mappings: every entry of a `ports:` list binds 127.0.0.1.
        if ports_indent is not None:
            item = _LIST_ITEM_RE.match(line)
            # YAML allows the list items at the key's own indent.
            if item and indent >= ports_indent:
                mapping = _unquote(item.group("value"))
                if not mapping.startswith("127.0.0.1:"):
                    problems.append(f"{where}: port {mapping!r} is not bound to 127.0.0.1")
                continue
            if indent > ports_indent:
                problems.append(f"{where}: long-form port mapping; use 127.0.0.1:HOST:CONTAINER")
                continue
            ports_indent = None
        ports = _PORTS_KEY_RE.match(line)
        if ports:
            rest = ports.group("rest").strip()
            if rest and not rest.startswith("#"):
                problems.append(f"{where}: ports not given as a block list; it cannot be checked")
            else:
                ports_indent = indent
            continue
        if _FLOW_PORTS_RE.search(line):
            problems.append(f"{where}: ports not given as a block list; it cannot be checked")

        if _BUILD_LINE_RE.match(line):
            problems.append(f"{where}: a service is built from source; the bundle must pull images")
        image = _IMAGE_LINE_RE.match(line)
        if image is None and not line.lstrip().startswith("#") and _ANY_IMAGE_KEY_RE.search(line):
            problems.append(
                f"{where}: image line not in the form 'image: <ref>'; it cannot be checked"
            )
        if image:
            images += 1
            ref = _unquote(image.group("ref"))
            pinned = _PINNED_REF_RE.match(ref)
            if not pinned:
                problems.append(f"{where}: image {ref!r} is not pinned as name:tag@sha256:<digest>")
            elif pinned.group("tag") == "latest":
                problems.append(f"{where}: image {ref!r} uses the moving tag 'latest'")

        collapsed = _collapse(line)
        pair = _KEY_VALUE_RE.match(collapsed)
        if pair and _SECRET_NAME_RE.search(pair.group("key")):
            value = _unquote(pair.group("value"))
            if value and value != _REQUIRED:
                problems.append(f"{where}: {pair.group('key')} is not a ${{VAR:?...}} reference")
        for userinfo in _USERINFO_RE.finditer(collapsed):
            if userinfo.group("password") != _REQUIRED:
                problems.append(f"{where}: URL carries a literal password")
    if images == 0:
        problems.append(f"{COMPOSE_NAME}: no image declared")
    return problems


def check_env_example(text: str) -> list[str]:
    problems: list[str] = []
    for number, line in enumerate(text.splitlines(), start=1):
        if line.lstrip().startswith("#"):
            continue
        match = _ENV_ASSIGN_RE.match(line)
        if not match:
            continue
        key, value = match.group("key"), _unquote(match.group("value"))
        if _SECRET_NAME_RE.search(key) and value:
            problems.append(
                f"{ENV_NAME}:{number}: {key} carries a value; an example file holds no credentials"
            )
    return problems


def check_files(files: Mapping[str, bytes]) -> list[str]:
    """Problems with a bundle's files (names, not secret values, are reported)."""
    problems: list[str] = []
    missing = sorted(BUNDLE_FILES - set(files))
    extra = sorted(set(files) - BUNDLE_FILES)
    problems += [f"missing file: {name}" for name in missing]
    problems += [f"unexpected file: {name}" for name in extra]
    if SUMS_NAME in files:
        listed: dict[str, str] = {}
        for line in files[SUMS_NAME].decode("utf-8", errors="replace").splitlines():
            digest, sep, name = line.partition("  ")
            if not sep or not re.fullmatch(r"[0-9a-f]{64}", digest):
                problems.append(f"{SUMS_NAME}: malformed line {line[:80]!r}")
                continue
            listed[name] = digest
        for name in sorted(set(files) - {SUMS_NAME}):
            if name not in listed:
                problems.append(f"{SUMS_NAME}: {name} is not listed")
            elif hashlib.sha256(files[name]).hexdigest() != listed[name]:
                problems.append(f"{SUMS_NAME}: {name} does not match its checksum")
        problems += [
            f"{SUMS_NAME}: lists {name}, which is not in the bundle"
            for name in sorted(set(listed) - set(files))
        ]
    # Not the preflight script: it names the marker in its own messages.
    for name in sorted((set(files) & BUNDLE_FILES) - {PREFLIGHT_NAME}):
        text = files[name].decode("utf-8", errors="replace")
        for placeholder in sorted(set(_PLACEHOLDER_RE.findall(text))):
            problems.append(f"{name}: unrendered template placeholder {placeholder}")
    if COMPOSE_NAME in files:
        problems += check_compose(files[COMPOSE_NAME].decode("utf-8", errors="replace"))
    if ENV_NAME in files:
        problems += check_env_example(files[ENV_NAME].decode("utf-8", errors="replace"))
    return problems


def _decompress_bounded(data: bytes) -> bytes:
    """Gunzip *data*, refusing more than MAX_DECOMPRESSED_BYTES of output.

    The bound applies before tarfile sees a byte, so neither a gzip bomb nor
    an oversized tar header (a PAX record is read whole) can exhaust memory.
    """
    if len(data) > MAX_ARCHIVE_BYTES:
        raise BundleError(f"archive is larger than {MAX_ARCHIVE_BYTES} bytes")
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(data), mode="rb") as gz:
            raw = gz.read(MAX_DECOMPRESSED_BYTES + 1)
    except (OSError, EOFError, zlib.error) as exc:
        raise BundleError(f"not a readable .tar.gz bundle: {exc}") from exc
    if len(raw) > MAX_DECOMPRESSED_BYTES:
        raise BundleError(f"archive decompresses to more than {MAX_DECOMPRESSED_BYTES} bytes")
    return raw


def read_bundle(data: bytes) -> tuple[str, dict[str, bytes], list[str]]:
    """Return (top directory, files, structural problems) of an archive.

    Bounded: at most MAX_DECOMPRESSED_BYTES decompressed, MAX_MEMBERS members
    and MAX_MEMBER_BYTES per member; anything over a limit raises BundleError.
    """
    raw = _decompress_bounded(data)
    problems: list[str] = []
    files: dict[str, bytes] = {}
    try:
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as tar:
            members: list[tarfile.TarInfo] = []
            for member in tar:
                if len(members) >= MAX_MEMBERS:
                    raise BundleError(f"archive has more than {MAX_MEMBERS} members")
                if member.size > MAX_MEMBER_BYTES:
                    raise BundleError(
                        f"member {member.name!r} is larger than {MAX_MEMBER_BYTES} bytes"
                    )
                members.append(member)
            tops = {member.name.split("/", 1)[0] for member in members}
            if len(tops) != 1:
                raise BundleError(f"expected one top-level directory, found {sorted(tops)}")
            top = tops.pop()
            if not top.startswith("novafabric-compose-"):
                problems.append(f"top-level directory {top!r} is not novafabric-compose-<version>")
            for member in members:
                if member.name == top:
                    if not member.isdir():
                        problems.append(f"{top} is not a directory")
                    continue
                name = member.name[len(top) + 1 :]
                if "/" in name or name in {"", ".", ".."}:
                    problems.append(f"unexpected path in bundle: {member.name!r}")
                    continue
                if not member.isreg():
                    problems.append(f"{name} is not a regular file")
                    continue
                if name in EXECUTABLE_FILES and member.mode & 0o111 != 0o111:
                    problems.append(f"{name} is not executable (mode {member.mode:04o})")
                extracted = tar.extractfile(member)
                if extracted is None:
                    problems.append(f"{name} cannot be read")
                    continue
                files[name] = extracted.read(MAX_MEMBER_BYTES + 1)
                if len(files[name]) > MAX_MEMBER_BYTES:
                    raise BundleError(f"member {name!r} is larger than {MAX_MEMBER_BYTES} bytes")
    except (tarfile.TarError, OSError, EOFError) as exc:
        raise BundleError(f"not a readable .tar.gz bundle: {exc}") from exc
    return top, files, problems


def check_bundle(data: bytes) -> list[str]:
    _top, files, problems = read_bundle(data)
    return problems + check_files(files)


# ── CLI ──────────────────────────────────────────────────────────────────────


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build or check a version-pinned single-host Docker Compose release bundle."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    build_p = sub.add_parser("build", help="render, check and write the bundle")
    build_p.add_argument("--version", required=True, help="release version, X.Y.Z (no 'v')")
    build_p.add_argument(
        "--digest",
        action="append",
        default=[],
        metavar="NAME=sha256:HEX",
        help="digest for one template image (repeatable); never fetched",
    )
    build_p.add_argument(
        "--digests-file",
        type=Path,
        help="file with one NAME=sha256:HEX per line ('#' comments allowed)",
    )
    build_p.add_argument("--out", type=Path, required=True, help="output directory")

    check_p = sub.add_parser("check", help="verify a built bundle; write nothing")
    check_p.add_argument("bundle", type=Path, help="path to novafabric-compose-<version>.tar.gz")

    args = parser.parse_args(argv)
    try:
        if args.command == "check":
            if args.bundle.stat().st_size > MAX_ARCHIVE_BYTES:
                raise BundleError(f"{args.bundle} is larger than {MAX_ARCHIVE_BYTES} bytes")
            problems = check_bundle(args.bundle.read_bytes())
            for problem in problems:
                print(f"compose-bundle: {problem}", file=sys.stderr)
            if problems:
                return 1
            print(f"compose-bundle: {args.bundle} OK")
            return 0

        pairs = [parse_digest(spec) for spec in args.digest]
        if args.digests_file is not None:
            pairs += read_digests_file(args.digests_file)
        bundle = build(args.version, collect_digests(pairs))
        args.out.mkdir(parents=True, exist_ok=True)
        target = args.out / bundle.file_name
        target.write_bytes(bundle.data)
        digest = hashlib.sha256(bundle.data).hexdigest()
        print(f"{digest}  {bundle.file_name}")
        return 0
    except (BundleError, OSError) as exc:
        print(f"compose-bundle: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
