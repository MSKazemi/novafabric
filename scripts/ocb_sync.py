#!/usr/bin/env python3
"""Move the OCB build config and its builder pin to the OpenTelemetry release in collector/go.mod.

Dependabot's ``gomod`` entry for ``/collector`` bumps ``collector/go.mod`` and ``go.sum`` only.
Three other places name the same OpenTelemetry release and must follow it, or
``TestBuilderConfigVersionsMatchGoMod`` (``collector/pkg/novasealbatchsigner``) fails:

* every ``gomod: go.opentelemetry.io/collector/... vX`` line of
  ``collector/ocb/builder-config.yaml``: a ``v1.x`` line takes the version of
  ``go.opentelemetry.io/collector/confmap``, every other line the version of
  ``go.opentelemetry.io/collector/otelcol`` (the same rule the Go test applies);
* the one ``go install go.opentelemetry.io/collector/cmd/builder@vX`` line of
  ``.github/workflows/collector-ci.yml`` (the builder version equals ``otelcol``);
* the ``cmd/builder@vX`` install commands written in the config's header comment and in
  ``docs/collector-reference.md``.

The prose versions in ``docs/collector-reference.md`` ("Versions." paragraph) are not
rewritten; update them by hand. Whether a config line follows ``otelcol`` or ``confmap`` is
decided by the version already on that line (``v1.x`` or not), not by go.mod, so a module that
moves from ``v0`` to ``v1`` upstream needs a manual edit of its line first.

Stdlib only. Usage, from the repository root::

    python3 scripts/ocb_sync.py           # rewrite the files that drifted
    python3 scripts/ocb_sync.py --check   # exit 1 and list the drift, write nothing
    make ocb-sync                         # the same as the first line

Exit codes: 0 in sync (or rewritten), 1 drift found with ``--check``, 2 a file is missing
or does not have the expected shape (nothing is written).
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]

GO_MOD = Path("collector/go.mod")
BUILDER_CONFIG = Path("collector/ocb/builder-config.yaml")
COLLECTOR_CI = Path(".github/workflows/collector-ci.yml")
COLLECTOR_DOC = Path("docs/collector-reference.md")

UNSTABLE_MODULE = "go.opentelemetry.io/collector/otelcol"
STABLE_MODULE = "go.opentelemetry.io/collector/confmap"

_GOMOD_PIN = re.compile(r"(?P<head>gomod:\s*go\.opentelemetry\.io/collector/\S+\s+)(?P<ver>v\S+)")
_BUILDER_REF = re.compile(
    r"(?P<head>go\.opentelemetry\.io/collector/cmd/builder@)(?P<ver>v[^\s`\"']+)"
)
_CI_BUILDER = re.compile(r"go install go\.opentelemetry\.io/collector/cmd/builder@v\S+")


class SyncError(Exception):
    """A file is missing or does not have the shape this script rewrites."""


@dataclass(frozen=True)
class Releases:
    """The two OpenTelemetry versions go.mod requires."""

    unstable: str  # go.opentelemetry.io/collector/otelcol (v0.x modules, the builder)
    stable: str  # go.opentelemetry.io/collector/confmap (v1.x modules)


def required_version(gomod: str, module: str) -> str:
    """The version ``gomod`` requires for ``module`` (direct or indirect)."""
    pattern = r"(?m)^\s*(?:require\s+)?" + re.escape(module) + r"\s+(v\S+)"
    match = re.search(pattern, gomod)
    if match is None:
        raise SyncError(f"{GO_MOD}: {module} is not required")
    return match.group(1)


def read_releases(gomod: str) -> Releases:
    return Releases(
        unstable=required_version(gomod, UNSTABLE_MODULE),
        stable=required_version(gomod, STABLE_MODULE),
    )


def sync_builder_config(text: str, releases: Releases) -> str:
    """Rewrite every upstream ``gomod:`` pin and every ``cmd/builder@`` reference."""
    if not _GOMOD_PIN.search(text):
        raise SyncError(f"{BUILDER_CONFIG}: no `gomod: go.opentelemetry.io/collector/...` line")

    def pin(match: re.Match[str]) -> str:
        want = releases.stable if match["ver"].startswith("v1.") else releases.unstable
        return match["head"] + want

    text = _GOMOD_PIN.sub(pin, text)
    return _BUILDER_REF.sub(lambda m: m["head"] + releases.unstable, text)


def sync_collector_ci(text: str, releases: Releases) -> str:
    """Rewrite the single OCB builder install; the Go test requires exactly one."""
    found = len(_CI_BUILDER.findall(text))
    if found != 1:
        raise SyncError(
            f"{COLLECTOR_CI}: expected exactly one `go install "
            f"go.opentelemetry.io/collector/cmd/builder@...` line, found {found}"
        )
    return _BUILDER_REF.sub(lambda m: m["head"] + releases.unstable, text)


def sync_doc(text: str, releases: Releases) -> str:
    """Rewrite the builder install commands in the collector reference."""
    return _BUILDER_REF.sub(lambda m: m["head"] + releases.unstable, text)


def _read(root: Path, rel: Path) -> str:
    path = root / rel
    if not path.is_file():
        raise SyncError(f"{rel}: not found under {root}")
    # open(), not read_text(): read_text() takes `newline` only from Python 3.13, and CI
    # runs 3.12. newline="" keeps CRLF line endings as they are.
    with path.open(encoding="utf-8", newline="") as handle:
        return handle.read()


def plan(root: Path) -> tuple[Releases, dict[Path, tuple[str, str]]]:
    """The go.mod releases and every target file as ``{path: (current text, synced text)}``."""
    releases = read_releases(_read(root, GO_MOD))
    rewrites = {
        BUILDER_CONFIG: sync_builder_config,
        COLLECTOR_CI: sync_collector_ci,
        COLLECTOR_DOC: sync_doc,
    }
    out: dict[Path, tuple[str, str]] = {}
    for rel, rewrite in rewrites.items():
        current = _read(root, rel)
        out[rel] = (current, rewrite(current, releases))
    return releases, out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument(
        "--check", action="store_true", help="list drift and exit 1 instead of rewriting"
    )
    parser.add_argument(
        "--root", type=Path, default=REPO, help="repository root (default: this checkout)"
    )
    args = parser.parse_args(argv)

    try:
        releases, files = plan(args.root)
    except SyncError as exc:
        print(f"ocb-sync: {exc}", file=sys.stderr)
        return 2

    drifted = [rel for rel, (current, synced) in files.items() if current != synced]
    target = f"otelcol {releases.unstable}, confmap {releases.stable} (from {GO_MOD})"
    if not drifted:
        print(f"ocb-sync: in sync with {target}")
        return 0
    if args.check:
        print(f"ocb-sync: these files do not match {target}:", file=sys.stderr)
        for rel in drifted:
            print(f"  {rel}", file=sys.stderr)
        print(
            "Run `make ocb-sync` (or python3 scripts/ocb_sync.py) to rewrite them.",
            file=sys.stderr,
        )
        return 1
    for rel in drifted:
        (args.root / rel).write_text(files[rel][1], encoding="utf-8", newline="")
        print(f"ocb-sync: rewrote {rel}")
    print(f"ocb-sync: now in sync with {target}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
