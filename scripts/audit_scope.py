#!/usr/bin/env python3
"""Decide whether a dependency audit has to run (RFC-0002 D1).

``pip-audit.yml`` and ``npm-audit.yml`` report on every pull request to ``main``, so that
their checks can be required without ever being left pending. They audit only when the pull
request changes a dependency manifest or lockfile of their ecosystem, or a file of the audit
itself (waivers, gate script, workflow, this script). Every other event always audits.

The changed files are those of the checked-out merge commit against its first parent, the tip
of the base branch, so the checkout needs ``fetch-depth: 2``. When they cannot be listed this
exits non-zero and the job fails: an audit is never skipped because the question could not be
answered.

Usage, from the root of the checkout::

    python3 scripts/audit_scope.py --ecosystem python|npm --event EVENT_NAME

Writes ``audit=true`` or ``audit=false`` to ``$GITHUB_OUTPUT`` and prints why.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

_SELF = "scripts/audit_scope.py"


@dataclass(frozen=True)
class Rule:
    """What one ecosystem's audit depends on."""

    #: File names, in any directory, of dependency manifests and lockfiles.
    names: re.Pattern[str]
    #: Repository paths of the audit's own inputs.
    paths: frozenset[str]


RULES = {
    "python": Rule(
        names=re.compile(r"pyproject\.toml|uv\.lock|.*requirements[\w.-]*\.(txt|in)"),
        paths=frozenset(
            {
                ".pip-audit-waivers.toml",
                "scripts/pip_audit_gate.py",
                ".github/workflows/pip-audit.yml",
                _SELF,
            }
        ),
    ),
    "npm": Rule(
        names=re.compile(r"package\.json|package-lock\.json|npm-shrinkwrap\.json|\.npmrc"),
        paths=frozenset(
            {
                ".npm-audit-waivers.toml",
                "scripts/npm_audit_gate.py",
                "scripts/pip_audit_gate.py",  # npm_audit_gate.py imports its waiver parser
                ".github/workflows/npm-audit.yml",
                _SELF,
            }
        ),
    ),
}


class ChangedFilesError(Exception):
    """The files a pull request changes could not be listed."""


def affects_audit(ecosystem: str, path: str) -> bool:
    """True when a change to ``path`` (repository-relative) calls for this ecosystem's audit."""
    rule = RULES[ecosystem]
    return path in rule.paths or rule.names.fullmatch(PurePosixPath(path).name) is not None


def _git(repo: Path, *args: str) -> bytes:
    try:
        proc = subprocess.run(
            ["git", *args], cwd=repo, capture_output=True, check=False, timeout=60
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ChangedFilesError(f"git {args[0]} did not run: {exc}") from exc
    if proc.returncode != 0:
        detail = proc.stderr.decode("utf-8", "replace").strip()
        raise ChangedFilesError(f"git {' '.join(args)} exited {proc.returncode}: {detail}")
    return proc.stdout


def changed_paths(repo: Path) -> list[str]:
    """The files the checked-out merge commit changes on top of its first parent."""
    _git(repo, "rev-parse", "--verify", "HEAD^2")  # a pull request is checked out as a merge
    # --no-renames: a moved lockfile must be listed under its old name too.
    listing = _git(repo, "diff", "--no-renames", "--name-only", "-z", "HEAD^1", "HEAD", "--")
    return [os.fsdecode(name) for name in listing.split(b"\0") if name]


def decide(ecosystem: str, event: str, repo: Path) -> tuple[bool, str]:
    """Whether to audit, and the sentence that says why."""
    if event != "pull_request":
        return True, f"audit: a {event or 'non-pull-request'} run always audits"
    changed = changed_paths(repo)
    if not changed:
        return True, "audit: the pull request lists no changed file, so nothing rules one out"
    matched = [path for path in changed if affects_audit(ecosystem, path)]
    if matched:
        return True, f"audit: the pull request changes {', '.join(map(repr, matched))}"
    return False, (
        f"not audited: none of the {len(changed)} changed file(s) is a {ecosystem} dependency "
        "manifest or lockfile, or a file of this audit. The daily scheduled run audits main."
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--ecosystem", choices=sorted(RULES), required=True)
    parser.add_argument("--event", required=True, help="the workflow's github.event_name")
    args = parser.parse_args(argv)
    try:
        audit, reason = decide(args.ecosystem, args.event, Path.cwd())
    except ChangedFilesError as exc:
        print(f"audit-scope: ERROR: cannot list the changed files: {exc}", file=sys.stderr)
        return 2
    print(f"audit-scope: {reason}")
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a", encoding="utf-8") as handle:
            handle.write(f"audit={'true' if audit else 'false'}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
