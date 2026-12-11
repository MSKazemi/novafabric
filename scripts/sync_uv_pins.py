#!/usr/bin/env python3
"""Set every ``astral-sh/setup-uv`` ``version:`` under .github to the Dockerfile's uv release.

CI and the container image build with one uv release. Dependabot's ``docker`` entry bumps
the ``FROM ghcr.io/astral-sh/uv:<tag>@sha256:... AS uv`` stage of ``deploy/docker/Dockerfile``
but does not read ``setup-uv`` inputs, so its uv pull request fails
``tests/docs/test_build_inputs_are_pinned.py`` until every ``version:`` follows. This script
makes that follow-up one command, run on the Dependabot branch.

It reads the workflows (``.github/workflows/*.yml``, ``*.yaml``) and the composite actions
(``.github/actions/**/action.yml``, ``action.yaml``), finds each step that uses
``astral-sh/setup-uv@...`` and rewrites the value of that step's ``version:`` input, keeping
its quoting and any trailing comment. Other inputs (``python-version:`` included) are left
alone. It also sets the uv stage of the other Dockerfiles that build with the same uv
(``FOLLOWER_DOCKERFILES``: the SLURM test bed) to the runtime image's exact
``uv:<tag>@sha256:<digest>``, so one Dependabot uv bump moves every image; a follower
that is absent from the tree is skipped. A setup-uv step without a ``version:`` input is an
error: the guard requires one, and this script does not invent YAML structure.

Stdlib only (the files are edited line by line, not re-serialised). Usage, from the
repository root::

    python3 scripts/sync_uv_pins.py           # rewrite the steps that drifted
    python3 scripts/sync_uv_pins.py --check   # exit 1 and list the drift, write nothing

Exit codes: 0 in sync (or rewritten), 1 drift found with ``--check``, 2 no uv stage in the
Dockerfile, no setup-uv step found, a setup-uv step without ``version:``, or a Dockerfile
(the runtime image's or a follower's) without exactly one uv stage pinned as
``uv:<tag>@sha256:<64 lowercase hex>`` (nothing is written).
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]

DOCKERFILE = Path("deploy/docker/Dockerfile")

#: Dockerfiles whose uv stage must name the same uv image (tag and digest) as DOCKERFILE.
FOLLOWER_DOCKERFILES = (Path("deploy/hpc/slurm-testbed/Dockerfile"),)

_DOCKERFILE_UV = re.compile(r"^FROM\s+ghcr\.io/astral-sh/uv:(?P<tag>[^@\s]+)@sha256:", re.M)
_DOCKERFILE_UV_REF = re.compile(
    r"^(?P<head>FROM\s+ghcr\.io/astral-sh/uv:)(?P<ref>[^@\s]+@sha256:[0-9a-f]{64})(?![0-9A-Za-z])",
    re.M,
)
_SETUP_UV_USES = re.compile(r"^\s*(?:-\s+)?uses:\s*[\"']?astral-sh/setup-uv@")
_STEP_START = re.compile(r"^(?P<indent>\s*)-\s")
_VERSION = re.compile(
    r"^(?P<head>\s*version:\s*)(?P<q>[\"']?)(?P<ver>[^\"'\s#]*)(?P=q)(?P<tail>\s*(?:#.*)?)$"
)


class SyncError(Exception):
    """The Dockerfile or a workflow does not have the shape this script rewrites."""


@dataclass(frozen=True)
class Pin:
    """One setup-uv ``version:`` line."""

    path: Path
    line: int  # 1-based
    version: str


def image_uv_version(dockerfile: str) -> str:
    match = _DOCKERFILE_UV.search(dockerfile)
    if match is None:
        raise SyncError(f"{DOCKERFILE}: no `FROM ghcr.io/astral-sh/uv:<tag>@sha256:` stage")
    return match["tag"]


def image_uv_ref(dockerfile: str, rel: Path) -> str:
    """The ``<tag>@sha256:<digest>`` of a Dockerfile's uv stage."""
    found = [m["ref"] for m in _DOCKERFILE_UV_REF.finditer(dockerfile)]
    if len(found) != 1:
        raise SyncError(
            f"{rel}: expected one `FROM ghcr.io/astral-sh/uv:<tag>@sha256:<digest>` stage, "
            f"found {len(found)}"
        )
    return found[0]


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _step_bounds(lines: list[str], uses_at: int) -> tuple[int, int]:
    """The ``[start, end)`` line range of the list item (step) holding ``lines[uses_at]``."""
    uses_indent = _indent(lines[uses_at])
    start = uses_at
    while start >= 0:
        match = _STEP_START.match(lines[start])
        if match and (start == uses_at or len(match["indent"]) < uses_indent):
            break
        start -= 1
    if start < 0:
        raise SyncError(f"line {uses_at + 1}: setup-uv `uses:` is not inside a step")
    step_indent = _indent(lines[start])
    end = start + 1
    while end < len(lines):
        stripped = lines[end].strip()
        if stripped and not stripped.startswith("#") and _indent(lines[end]) <= step_indent:
            break
        end += 1
    return start, end


def find_pins(rel: Path, text: str) -> list[Pin]:
    """Every setup-uv ``version:`` line in one workflow or action file."""
    lines = text.splitlines()
    pins: list[Pin] = []
    for i, line in enumerate(lines):
        if not _SETUP_UV_USES.match(line):
            continue
        start, end = _step_bounds(lines, i)
        found = [
            Pin(rel, j + 1, m["ver"])
            for j in range(start, end)
            if (m := _VERSION.match(lines[j])) is not None
        ]
        if not found:
            raise SyncError(f"{rel}:{i + 1}: setup-uv step has no `version:` input; add one")
        pins.extend(found)
    return pins


def rewrite(text: str, pins: list[Pin], version: str) -> str:
    """``text`` with the given pins' values set to ``version``."""
    lines = text.splitlines(keepends=True)
    for pin in pins:
        raw = lines[pin.line - 1]
        body = raw.rstrip("\r\n")
        newline = raw[len(body) :]
        match = _VERSION.match(body)
        assert match is not None  # find_pins matched this line
        lines[pin.line - 1] = (
            f"{match['head']}{match['q']}{version}{match['q']}{match['tail']}{newline}"
        )
    return "".join(lines)


def read_keeping_newlines(path: Path) -> str:
    """``path``'s text with CRLF kept (``read_text(newline=...)`` needs Python 3.13; CI is 3.12)."""
    with path.open(encoding="utf-8", newline="") as handle:
        return handle.read()


def target_files(root: Path) -> list[Path]:
    """Workflows and composite actions, relative to ``root``, in a stable order."""
    github = root / ".github"
    found = [*github.glob("workflows/*.yml"), *github.glob("workflows/*.yaml")]
    found += [*github.glob("actions/**/action.yml"), *github.glob("actions/**/action.yaml")]
    return sorted(p.relative_to(root) for p in found)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument(
        "--check", action="store_true", help="list drift and exit 1 instead of rewriting"
    )
    parser.add_argument(
        "--root", type=Path, default=REPO, help="repository root (default: this checkout)"
    )
    args = parser.parse_args(argv)
    root: Path = args.root

    try:
        dockerfile = root / DOCKERFILE
        if not dockerfile.is_file():
            raise SyncError(f"{DOCKERFILE}: not found under {root}")
        image_text = dockerfile.read_text(encoding="utf-8")
        want = image_uv_version(image_text)
        want_ref = image_uv_ref(image_text, DOCKERFILE)
        followers = {
            rel: read_keeping_newlines(root / rel)
            for rel in FOLLOWER_DOCKERFILES
            if (root / rel).is_file()
        }
        follower_refs = {rel: image_uv_ref(text, rel) for rel, text in followers.items()}
        texts = {rel: read_keeping_newlines(root / rel) for rel in target_files(root)}
        pins = {rel: find_pins(rel, text) for rel, text in texts.items()}
    except SyncError as exc:
        print(f"sync-uv-pins: {exc}", file=sys.stderr)
        return 2

    total = sum(len(p) for p in pins.values())
    if total == 0:
        print("sync-uv-pins: no astral-sh/setup-uv step found under .github", file=sys.stderr)
        return 2
    drift = [pin for file_pins in pins.values() for pin in file_pins if pin.version != want]
    stale = sorted(rel for rel, ref in follower_refs.items() if ref != want_ref)
    if not drift and not stale:
        print(
            f"sync-uv-pins: all {total} setup-uv steps and {len(followers)} other image(s) "
            f"use uv {want} ({DOCKERFILE})"
        )
        return 0
    if args.check:
        print(
            f"sync-uv-pins: {DOCKERFILE} builds with uv {want}; these differ:",
            file=sys.stderr,
        )
        for pin in drift:
            print(f"  {pin.path}:{pin.line}: {pin.version!r}", file=sys.stderr)
        for rel in stale:
            print(f"  {rel}: uv stage {follower_refs[rel]!r}", file=sys.stderr)
        print("Run `python3 scripts/sync_uv_pins.py` to rewrite them.", file=sys.stderr)
        return 1
    for rel in sorted({pin.path for pin in drift}):
        (root / rel).write_text(rewrite(texts[rel], pins[rel], want), encoding="utf-8", newline="")
        print(f"sync-uv-pins: rewrote {rel}")
    for rel in stale:
        text = _DOCKERFILE_UV_REF.sub(lambda m: f"{m['head']}{want_ref}", followers[rel], count=1)
        (root / rel).write_text(text, encoding="utf-8", newline="")
        print(f"sync-uv-pins: rewrote the uv stage of {rel}")
    print(
        f"sync-uv-pins: all {total} setup-uv steps and {len(followers)} other image(s) "
        f"now use uv {want}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
