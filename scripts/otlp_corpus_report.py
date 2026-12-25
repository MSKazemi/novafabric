#!/usr/bin/env python3
"""Run the OTLP import tests and print a record of the corpus they ran on, as Markdown.

    uv run python scripts/otlp_corpus_report.py
    uv run python scripts/otlp_corpus_report.py --out report.md -- -n auto

The corpus is the committed exports the importer is tested with (``CORPUS``); the seeded
faults (a dropped, repeated, reordered or foreign span, a missing end time ...) are applied
to them by the tests themselves (``RUNNER``), so both are hashed. A hash is the SHA-256
of the ``sha256sum`` lines of the files git tracks there, in byte order of their paths.
To check the corpus hash without this script:

    git ls-files -z tests/fixtures/otlp tests/fixtures/otlp_content_defaults \\
      tests/fixtures/otlp_seeded_faults | LC_ALL=C sort -z | xargs -0 sha256sum | sha256sum

Counts come from pytest's JUnit file, not from its exit code alone. Arguments after ``--``
go to pytest. Exit: 0 when every case that ran passed on a clean checkout; 1 when a case
failed, none ran, pytest did not finish or a tracked file differs from the commit. The
report is printed in every one of these cases, and says which.
"""

from __future__ import annotations

import argparse
import hashlib
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
CORPUS = (
    "tests/fixtures/otlp",
    "tests/fixtures/otlp_content_defaults",
    "tests/fixtures/otlp_seeded_faults",
)
RUNNER = ("tests/otel", ":(glob)tests/serve/test_otlp_*.py")


@dataclass
class Outcome:
    """What pytest's JUnit file says. ``cases`` includes the skipped ones."""

    cases: int = 0
    failed: list[str] = field(default_factory=list)
    skipped: int = 0
    known_limits: int = 0


def _git(*args: str) -> str:
    done = subprocess.run(
        ["git", *args], cwd=REPO, capture_output=True, text=True, check=True
    )
    return done.stdout


def tracked(paths: tuple[str, ...]) -> list[str]:
    return sorted(filter(None, _git("ls-files", "-z", "--", *paths).split("\0")), key=str.encode)


def tree_hash(root: Path, names: list[str]) -> str:
    lines = (
        f"{hashlib.sha256((root / name).read_bytes()).hexdigest()}  {name}\n" for name in names
    )
    return hashlib.sha256("".join(lines).encode()).hexdigest()


def read_outcome(junit: Path) -> Outcome:
    outcome = Outcome()
    for case in ET.parse(junit).getroot().iter("testcase"):  # noqa: S314 - our own file
        outcome.cases += 1
        name = case.get("name", "")
        if case.find("failure") is not None or case.find("error") is not None:
            outcome.failed.append(f"{case.get('classname', '')}::{name}")
        elif case.find("skipped") is not None:
            outcome.skipped += 1
        if name.startswith("test_limit_"):
            outcome.known_limits += 1
    return outcome


def render(
    *, commit: str, changed: int, corpus: tuple[int, str], runner: tuple[int, str],
    outcome: Outcome | None, pytest_exit: int, when: str,
) -> tuple[str, bool]:
    """The Markdown record, and whether it is a clean pass."""
    ran = outcome.cases - outcome.skipped if outcome else 0
    finished = outcome is not None and pytest_exit in (0, 1)
    ok = bool(finished and outcome and ran and not outcome.failed and pytest_exit == 0
              and not changed)
    state = f"**{changed} tracked file(s) differ from it**" if changed else "clean checkout"
    lines = [
        "### OTLP import corpus run",
        "",
        "| | |",
        "|---|---|",
        f"| Result | {'PASS' if ok else 'NOT A PASS'} |",
        f"| Commit | `{commit}` ({state}) |",
        f"| Corpus | {corpus[0]} files, sha256 `{corpus[1]}` |",
        f"| Test files | {runner[0]} files, sha256 `{runner[1]}` |",
    ]
    if outcome is None:
        lines.append(f"| Cases | not counted: pytest wrote no report (exit {pytest_exit}) |")
    else:
        lines += [
            f"| Cases run | {ran} |",
            f"| Failures | {len(outcome.failed)} |",
            f"| Skipped (not run) | {outcome.skipped} |",
            f"| Cases named as a known limit (`test_limit_*`) | {outcome.known_limits} |",
        ]
        if not finished:
            lines.append(f"| pytest | did not finish (exit {pytest_exit}) |")
    lines += [
        f"| Python | {sys.version.split()[0]} |",
        f"| Run at | {when} |",
        "",
        "A pass means the importer does what the tests pin. Some of them pin a known limit "
        "(for example, spans of two traces in one export are merged and reported), so 0 "
        "failures does not mean that no limit exists.",
    ]
    if outcome and outcome.failed:
        lines += ["", "Failed:", *(f"- `{name}`" for name in outcome.failed)]
    return "\n".join(lines) + "\n", ok


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--out", type=Path, help="also write the report to this file")
    parser.add_argument("pytest_args", nargs="*", help="arguments for pytest, after --")
    args = parser.parse_args(argv)

    corpus, runner = tracked(CORPUS), tracked(RUNNER)
    tests = [name for name in runner if Path(name).name.startswith("test_")]
    before = (tree_hash(REPO, corpus), tree_hash(REPO, runner))
    with tempfile.TemporaryDirectory(prefix="otlp-corpus-") as tmp:
        junit = Path(tmp) / "junit.xml"
        # pytest's own output goes to stderr: stdout is the report, ready to paste.
        done = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", f"--junitxml={junit}", *tests,
             *args.pytest_args],
            cwd=REPO, stdout=sys.stderr, check=False,
        )
        outcome = read_outcome(junit) if junit.is_file() else None
    if (tree_hash(REPO, corpus), tree_hash(REPO, runner)) != before:
        print("the corpus or the tests changed during the run", file=sys.stderr)
        return 1
    text, ok = render(
        commit=_git("rev-parse", "HEAD").strip(),
        changed=len(_git("status", "--porcelain", "--untracked-files=no").splitlines()),
        corpus=(len(corpus), before[0]), runner=(len(runner), before[1]),
        outcome=outcome, pytest_exit=done.returncode,
        when=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    )
    print(text, end="")
    if args.out:
        args.out.write_text(text, encoding="utf-8")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
