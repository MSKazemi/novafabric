#!/usr/bin/env python3
"""Stamp and check the build commit (``build_sha``) of a release artifact.

A candidate and the release cut from it share a version, so a release build must say
which commit it came from. These commands are the release workflows' gate: each exits 1
when an artifact reports ``unknown``, no commit, or a commit other than ``--sha``,
which every command requires.

* ``wheel PATH``           the wheel carries ``novafabric/_build_info.py`` with a commit.
* ``version-output``       ``nova --version`` text (stdin or ``--text``) names a stamped build
                           commit; a source checkout's "git <sha>, not a release build" fails.
* ``stamp-chart CHART``    write the commit into ``Chart.yaml`` before ``helm package``.
* ``chart PATH.tgz``       the packaged chart carries a commit.

Stdlib only, no network, and the wheel is read as data: nothing in it is imported or run.
"""

from __future__ import annotations

import argparse
import re
import sys
import tarfile
import zipfile
from pathlib import Path

SHA_RE = re.compile(r"^[0-9a-f]{7,40}$")
STAMP_IN_WHEEL = "novafabric/_build_info.py"
ANNOTATION = "novafabric.ai/build-sha"

_STAMP_LINE = re.compile(r'^BUILD_SHA\s*=\s*"([^"\n]*)"\s*$', re.MULTILINE)
_VERSION_LINE = re.compile(r"^novafabric (\S+) \(build (\S+)\)$")
# A source checkout's git commit: shown, but labelled as not a release build.
_GIT_LINE = re.compile(r"^novafabric (\S+) \(git (\S+), not a release build\)$")
_ANNOTATION_LINE = re.compile(
    rf'^(?P<indent>[ \t]+){re.escape(ANNOTATION)}:[ \t]*"?(?P<value>[^"\s]*)"?[ \t]*$',
    re.MULTILINE,
)


class StampError(Exception):
    """An artifact does not report a usable build commit."""


def _require(sha: str, expected: str | None, where: str) -> str:
    if sha == "unknown" or not SHA_RE.fullmatch(sha):
        raise StampError(f"{where} reports build_sha {sha!r}, not a commit id")
    if expected is not None and sha != expected:
        raise StampError(f"{where} reports build_sha {sha}, expected {expected}")
    return sha


def wheel_build_sha(path: Path) -> str | None:
    """The commit stamped into a wheel, read as text; ``None`` when it has no stamp."""
    with zipfile.ZipFile(path) as wheel:
        try:
            text = wheel.read(STAMP_IN_WHEEL).decode("utf-8")
        except KeyError:
            return None
    match = _STAMP_LINE.search(text)
    return match.group(1) if match else None


def check_wheel(path: Path, expected: str | None) -> str:
    sha = wheel_build_sha(path)
    if sha is None:
        raise StampError(f"{path.name} has no {STAMP_IN_WHEEL}: it would report build_sha unknown")
    return _require(sha, expected, path.name)


def check_version_output(text: str, expected: str | None, version: str | None) -> str:
    match = _VERSION_LINE.fullmatch(text.strip())
    if match is None and _GIT_LINE.fullmatch(text.strip()):
        raise StampError(
            "`nova --version` shows a source checkout's git commit, not a release build: "
            "the artifact carries no stamp"
        )
    if match is None:
        raise StampError(
            f"`nova --version` printed {text.strip()!r}, not 'novafabric X (build SHA)'"
        )
    if version is not None and match.group(1) != version:
        raise StampError(f"`nova --version` reports version {match.group(1)}, expected {version}")
    return _require(match.group(2), expected, "`nova --version`")


def chart_annotation(chart_yaml: str) -> str | None:
    match = _ANNOTATION_LINE.search(chart_yaml)
    return match.group("value") if match else None


def stamp_chart_text(chart_yaml: str, sha: str) -> str:
    """Chart.yaml text with the build-sha annotation set to *sha* (it must already exist)."""
    _require(sha, None, "the commit to stamp")
    stamped, n = _ANNOTATION_LINE.subn(
        lambda m: f'{m.group("indent")}{ANNOTATION}: "{sha}"', chart_yaml
    )
    if n != 1:
        raise StampError(f"Chart.yaml must hold exactly one {ANNOTATION} annotation, found {n}")
    return stamped


def check_chart(path: Path, expected: str | None) -> str:
    with tarfile.open(path, "r:gz") as tar:
        member = tar.extractfile("novafabric/Chart.yaml")
        if member is None:
            raise StampError(f"{path.name} has no novafabric/Chart.yaml")
        text = member.read().decode("utf-8")
    sha = chart_annotation(text)
    if sha is None:
        raise StampError(f"{path.name}: Chart.yaml has no {ANNOTATION} annotation")
    return _require(sha, expected, path.name)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("wheel", "chart"):
        p = sub.add_parser(name)
        p.add_argument("path", type=Path)
        p.add_argument("--sha", required=True)
    p = sub.add_parser("version-output")
    p.add_argument("--text", help="the output to check; read from stdin when omitted")
    p.add_argument("--sha", required=True)
    p.add_argument("--version")
    p = sub.add_parser("stamp-chart")
    p.add_argument("path", type=Path)
    p.add_argument("--sha", required=True)
    args = parser.parse_args(argv)
    try:
        if args.cmd == "wheel":
            print(f"{args.path.name}: build_sha {check_wheel(args.path, args.sha)}")
        elif args.cmd == "chart":
            print(f"{args.path.name}: build_sha {check_chart(args.path, args.sha)}")
        elif args.cmd == "version-output":
            text = args.text if args.text is not None else sys.stdin.read()
            print(f"build_sha {check_version_output(text, args.sha, args.version)}")
        else:
            args.path.write_text(
                stamp_chart_text(args.path.read_text(encoding="utf-8"), args.sha),
                encoding="utf-8",
            )
            print(f"{args.path}: {ANNOTATION} {args.sha}")
    except (StampError, OSError, zipfile.BadZipFile, tarfile.TarError) as exc:
        print(f"::error::{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
