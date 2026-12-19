#!/usr/bin/env python3
# Copyright 2024 NovaFabric Contributors
# Apache-2.0 License
"""Small decisions of the Helm chart signing path, kept out of workflow YAML (issue #221).

Two things the release workflows need and that are easy to get subtly wrong in shell:

* ``digest FILE`` - read the OCI digest of a chart from the text ``helm pull`` printed. There
  must be exactly one ``Digest: sha256:<64 hex>`` line; none, two, or a malformed one is an
  error, never a guess.
* ``requires-signature VERSION`` - whether a release is expected to carry a chart signature and
  provenance attestation. Releases before ``FIRST_SIGNED_CHART_VERSION`` were published before
  ``publish-chart.yml`` signed the chart and stay checked as they always were (chart files
  against the tagged source). Their charts cannot be signed afterwards.

Standard library only: it runs on a clean runner before anything is installed.

Exit codes: 0 done (``requires-signature`` prints ``true`` or ``false``), 1 a digest could not be
read, 2 usage error or a version that is not ``X.Y.Z``.
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Sequence
from pathlib import Path

#: The first release whose chart is signed and attested by ``publish-chart.yml``. Experimental:
#: it names the release built with that change, and no tag run has exercised it yet.
FIRST_SIGNED_CHART_VERSION = "0.116.0"

EXIT_OK = 0
EXIT_NO_DIGEST = 1
EXIT_USAGE = 2

_VERSION = re.compile(r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$")
_DIGEST_LINE = re.compile(r"^Digest:[ \t]*(\S.*?)[ \t]*$", re.MULTILINE)
_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")

#: ``helm pull`` output is a few lines; refuse anything that is not.
MAX_LOG_BYTES = 1 << 20


class ChartCheckError(Exception):
    """The input is not what the check needs."""


def parse_version(version: str) -> tuple[int, int, int]:
    """``X.Y.Z`` as numbers (so 0.9.0 sorts before 0.116.0). Anything else is refused."""
    match = _VERSION.match(version)
    if match is None:
        raise ChartCheckError(f"not a release version: {version!r} (expected X.Y.Z)")
    major, minor, patch = (int(part) for part in match.groups())
    return major, minor, patch


def requires_signature(version: str) -> bool:
    """True when ``version`` is at or above ``FIRST_SIGNED_CHART_VERSION``."""
    return parse_version(version) >= parse_version(FIRST_SIGNED_CHART_VERSION)


def chart_digest(text: str) -> str:
    """The single OCI digest in ``helm pull`` output, or ``ChartCheckError``."""
    found = _DIGEST_LINE.findall(text)
    if len(found) != 1:
        raise ChartCheckError(f"expected exactly one 'Digest:' line, found {len(found)}")
    if _DIGEST.match(found[0]) is None:
        raise ChartCheckError(f"the digest is not sha256:<64 lowercase hex>: {found[0]!r}")
    return str(found[0])


def _read_log(path: Path) -> str:
    try:
        with path.open("rb") as handle:
            raw = handle.read(MAX_LOG_BYTES + 1)
    except OSError as exc:
        raise ChartCheckError(f"cannot read {path}: {exc.strerror or exc}") from exc
    if len(raw) > MAX_LOG_BYTES:
        raise ChartCheckError(f"{path} is larger than {MAX_LOG_BYTES} bytes")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ChartCheckError(f"{path} is not UTF-8 text") from exc


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    sub = parser.add_subparsers(dest="command", required=True)
    digest = sub.add_parser("digest", help="print the chart digest from `helm pull` output")
    digest.add_argument("file", type=Path)
    needs = sub.add_parser(
        "requires-signature", help=f"print true for releases from {FIRST_SIGNED_CHART_VERSION}"
    )
    needs.add_argument("version")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "digest":
            print(chart_digest(_read_log(args.file)))
        else:
            print("true" if requires_signature(args.version) else "false")
    except ChartCheckError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_NO_DIGEST if args.command == "digest" else EXIT_USAGE
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
