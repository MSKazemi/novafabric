#!/usr/bin/env python3
# Copyright 2024 NovaFabric Contributors
# Apache-2.0 License
"""Fold ``changelog.d/*.md`` fragments into ``CHANGELOG.md`` at release time.

A change adds one file, ``changelog.d/<slug>.md``, instead of editing ``CHANGELOG.md``, so two
pull requests never touch the same lines. A fragment is a small front matter naming the
Keep a Changelog section, then the entry in the changelog's own style::

    ---
    section: Fixed
    ---

    - **What changed, in one sentence.** Detail, the effect on a user, how to upgrade.

This script, run by a maintainer when a release is prepared:

* validates every fragment (``--check`` stops here and writes nothing);
* appends each fragment's entry to its section of ``## [Unreleased]``: sections in the order
  Added, Changed, Deprecated, Removed, Fixed, Security, entries already in ``[Unreleased]``
  first and the fragments after them in slug order. Nothing is dropped or duplicated;
* writes ``CHANGELOG.md``, then deletes the folded fragments (``README.md`` stays);
* with ``--version X.Y.Z --date YYYY-MM-DD``, also cuts the release the way the runbook does by
  hand: ``## [Unreleased]`` becomes ``## [X.Y.Z] - YYYY-MM-DD`` and an empty ``## [Unreleased]``
  is left above it. The summary paragraph under the version heading, the version bump and the
  other date surfaces are still written by hand.

Running it again is harmless, and a tree with no fragments is left exactly as it was.

Exit codes: 0 done (or nothing to do), 1 a fragment or an argument is invalid, 2 the changelog
cannot take the fold (no ``[Unreleased]`` heading, an empty release, an unreadable file).

Usage::

    uv run python scripts/fold-changelog.py --check
    uv run python scripts/fold-changelog.py
    uv run python scripts/fold-changelog.py --version 0.114.0 --date 2026-12-20
"""

from __future__ import annotations

import argparse
import datetime
import os
import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

#: Keep a Changelog order. A fragment names exactly one of these.
SECTIONS: tuple[str, ...] = ("Added", "Changed", "Deprecated", "Removed", "Fixed", "Security")

FRAGMENT_DIR = "changelog.d"
#: Files in the folder that are not fragments.
NOT_FRAGMENTS = frozenset({"README.md", ".gitkeep"})
_SLUG_FILE = re.compile(r"^[a-z0-9][a-z0-9._-]*\.md$")
_VERSION = re.compile(r"^\d+\.\d+\.\d+$")
_UNRELEASED = re.compile(r"^## \[Unreleased\][ \t]*$", re.MULTILINE)
_NEXT_RELEASE = re.compile(r"^## \[", re.MULTILINE)
_SECTION_HEADING = re.compile(r"^### (.+?)[ \t]*$")
_ANY_HEADING = re.compile(r"^#{1,6}[ \t]")
_FENCE = re.compile(r"^[ \t]*(```+|~~~+)")


class FragmentError(ValueError):
    """A fragment does not follow the format."""


class ChangelogError(ValueError):
    """``CHANGELOG.md`` cannot take the fold or the cut."""


@dataclass(frozen=True)
class Fragment:
    slug: str
    section: str
    body: str


def _outside_fences(lines: Sequence[str]) -> list[tuple[int, str]]:
    """``(index, line)`` of each line outside a fenced code block (fence lines excluded)."""
    out: list[tuple[int, str]] = []
    fence = ""
    for i, line in enumerate(lines):
        mark = _FENCE.match(line)
        if mark:
            if not fence:
                fence = mark.group(1)[0]
            elif mark.group(1)[0] == fence:
                fence = ""
            continue
        if not fence:
            out.append((i, line))
    return out


def parse_fragment(name: str, text: str) -> Fragment:
    """The fragment in ``text``, or :class:`FragmentError` saying what is wrong with ``name``."""
    if not _SLUG_FILE.match(name):
        raise FragmentError(
            f"{name}: the file name must be lower case letters, digits, '.', '_' or '-' and end "
            "in .md (the part before .md is the slug)"
        )
    lines = text.replace("\r\n", "\n").split("\n")
    if lines[0].strip() != "---":
        raise FragmentError(f"{name}: the first line must be '---' (the front matter)")
    try:
        end = next(i for i in range(1, len(lines)) if lines[i].strip() == "---")
    except StopIteration:
        raise FragmentError(f"{name}: the front matter is not closed by a second '---'") from None

    keys: dict[str, str] = {}
    for raw in lines[1:end]:
        if not raw.strip():
            continue
        key, sep, value = raw.partition(":")
        if not sep or key.strip() != key or not key:
            raise FragmentError(f"{name}: front matter line {raw!r} is not 'key: value'")
        if key != "section":
            raise FragmentError(f"{name}: unknown front matter key {key!r}; use 'section'")
        keys[key] = value.strip()
    if "section" not in keys:
        raise FragmentError(f"{name}: front matter has no 'section: <name>' line")
    section = keys["section"]
    if section not in SECTIONS:
        raise FragmentError(
            f"{name}: unknown section {section!r}; use one of {', '.join(SECTIONS)} "
            "(exact spelling)"
        )

    body_lines = [line.rstrip() for line in lines[end + 1 :]]
    while body_lines and not body_lines[0]:
        body_lines.pop(0)
    while body_lines and not body_lines[-1]:
        body_lines.pop()
    if not body_lines:
        raise FragmentError(f"{name}: the entry is empty")
    if not body_lines[0].startswith("- "):
        raise FragmentError(f"{name}: the entry must start with '- ' like every changelog entry")
    for _, line in _outside_fences(body_lines):
        if _ANY_HEADING.match(line):
            raise FragmentError(
                f"{name}: a heading inside the entry would split the changelog; "
                "the section comes from the front matter"
            )
    return Fragment(slug=name[: -len(".md")], section=section, body="\n".join(body_lines))


def load_fragments(directory: Path) -> tuple[list[Fragment], list[FragmentError]]:
    """Every fragment in ``directory`` in fold order, and every problem found."""
    fragments: list[Fragment] = []
    problems: list[FragmentError] = []
    if not directory.is_dir():
        return fragments, problems
    for path in sorted(directory.iterdir(), key=lambda p: p.name):
        if path.name in NOT_FRAGMENTS:
            continue
        if path.is_dir():
            problems.append(
                FragmentError(f"{path.name}/: a directory has no place in {FRAGMENT_DIR}/")
            )
            continue
        if path.suffix != ".md" or not _SLUG_FILE.match(path.name):
            problems.append(
                FragmentError(f"{path.name}: not a fragment; a fragment is <slug>.md (lower case)")
            )
            continue
        try:
            text = path.read_text(encoding="utf-8")
            fragments.append(parse_fragment(path.name, text))
        except (OSError, UnicodeDecodeError) as exc:
            problems.append(FragmentError(f"{path.name}: unreadable ({exc})"))
        except FragmentError as exc:
            problems.append(exc)
    fragments.sort(key=lambda f: (SECTIONS.index(f.section), f.slug))
    return fragments, problems


def _unreleased_span(text: str) -> tuple[int, int, int]:
    """``(heading_start, body_start, body_end)`` of ``## [Unreleased]`` in ``text``."""
    found = _UNRELEASED.search(text)
    if not found:
        raise ChangelogError("CHANGELOG.md has no '## [Unreleased]' heading to fold into")
    if _UNRELEASED.search(text, found.end()):
        raise ChangelogError("CHANGELOG.md has more than one '## [Unreleased]' heading")
    body_start = found.end()
    following = _NEXT_RELEASE.search(text, body_start)
    return found.start(), body_start, following.start() if following else len(text)


def _split_block(block: str) -> tuple[str, list[tuple[str, str]]]:
    """The text before the first ``###`` heading, and ``(name, body)`` for each section."""
    lines = block.split("\n")
    inside = {i for i, _ in _outside_fences(lines)}
    heads = [
        (i, m.group(1))
        for i, line in enumerate(lines)
        if i in inside and (m := _SECTION_HEADING.match(line))
    ]
    if not heads:
        return block.strip("\n"), []
    preamble = "\n".join(lines[: heads[0][0]]).strip("\n")
    sections: list[tuple[str, str]] = []
    names: set[str] = set()
    for n, (i, name) in enumerate(heads):
        stop = heads[n + 1][0] if n + 1 < len(heads) else len(lines)
        if name in names:
            raise ChangelogError(f"[Unreleased] has two '### {name}' sections; merge them first")
        names.add(name)
        sections.append((name, "\n".join(lines[i + 1 : stop]).strip("\n")))
    return preamble, sections


def _contains_block(haystack: str, needle: str) -> bool:
    return f"\n{needle}\n" in f"\n{haystack}\n"


def fold(changelog: str, fragments: Sequence[Fragment]) -> str:
    """``changelog`` with each fragment's entry added to its section of ``[Unreleased]``.

    With no fragment the text comes back unchanged. An entry already present, line for line, in
    its section (a fold that stopped before its fragments were deleted) is not added again.
    """
    if not fragments:
        return changelog
    start, body_start, body_end = _unreleased_span(changelog)
    preamble, sections = _split_block(changelog[body_start:body_end])
    bodies = dict(sections)
    order = [name for name in SECTIONS if name in bodies] + [
        name for name, _ in sections if name not in SECTIONS
    ]
    for fragment in sorted(fragments, key=lambda f: (SECTIONS.index(f.section), f.slug)):
        existing = bodies.get(fragment.section, "")
        if _contains_block(existing, fragment.body):
            continue
        bodies[fragment.section] = f"{existing}\n\n{fragment.body}" if existing else fragment.body
        if fragment.section not in order:
            order.append(fragment.section)
    ranked = [n for n in SECTIONS if n in order] + [n for n in order if n not in SECTIONS]
    parts = ([preamble] if preamble else []) + [f"### {n}\n\n{bodies[n]}" for n in ranked]
    block = "\n\n".join(parts)
    rest = changelog[body_end:]
    tail = f"\n\n{rest}" if rest else "\n"
    return f"{changelog[:start]}## [Unreleased]\n\n{block}{tail}"


def cut_release(changelog: str, version: str, date: str) -> str:
    """``[Unreleased]`` renamed ``[version] - date``, with an empty ``[Unreleased]`` above it."""
    if not _VERSION.match(version):
        raise ValueError(f"--version must look like 1.2.3, not {version!r}")
    try:
        datetime.date.fromisoformat(date)
    except ValueError:
        raise ValueError(f"--date must be a real day written YYYY-MM-DD, not {date!r}") from None
    if len(date) != 10:
        raise ValueError(f"--date must be written YYYY-MM-DD, not {date!r}")
    if re.search(rf"^## \[{re.escape(version)}\]", changelog, re.MULTILINE):
        raise ValueError(f"CHANGELOG.md already has a release heading for {version}")
    start, body_start, body_end = _unreleased_span(changelog)
    if not changelog[body_start:body_end].strip():
        raise ChangelogError("[Unreleased] is empty: there is nothing to release")
    return (
        f"{changelog[:start]}## [Unreleased]\n\n## [{version}] - {date}"
        f"{changelog[body_start:]}"
    )


def _write_atomically(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8", newline="")
    os.replace(tmp, path)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    parser.add_argument("--check", action="store_true", help="validate only; write nothing")
    parser.add_argument("--version", help="also cut the release heading ## [VERSION] - DATE")
    parser.add_argument("--date", help="release date, YYYY-MM-DD (the UTC day of the tag)")
    parser.add_argument(
        "--root",
        type=Path,
        default=Path(__file__).resolve().parent.parent,
        help="repository root (default: this checkout)",
    )
    args = parser.parse_args(argv)

    if (args.version is None) != (args.date is None):
        print("error: --version and --date go together", file=sys.stderr)
        return 1

    changelog_path = args.root / "CHANGELOG.md"
    fragments, problems = load_fragments(args.root / FRAGMENT_DIR)
    if problems:
        print(f"{len(problems)} invalid fragment(s) in {FRAGMENT_DIR}/:", file=sys.stderr)
        for problem in problems:
            print(f"  {problem}", file=sys.stderr)
        return 1

    try:
        original = changelog_path.read_text(encoding="utf-8")
        folded = fold(original, fragments)
        result = cut_release(folded, args.version, args.date) if args.version else folded
    except ValueError as exc:
        # ChangelogError is a ValueError: a bad --version/--date/duplicate heading is the caller's
        # mistake (1), an unusable changelog is not (2).
        print(f"error: {exc}", file=sys.stderr)
        return 2 if isinstance(exc, ChangelogError) else 1
    except (OSError, UnicodeDecodeError) as exc:
        print(f"error: cannot read {changelog_path}: {exc}", file=sys.stderr)
        return 2

    if args.check:
        print(f"ok: {len(fragments)} fragment(s) valid; CHANGELOG.md would take the fold")
        return 0

    if result != original:
        _write_atomically(changelog_path, result)
    removed = 0
    for path in sorted((args.root / FRAGMENT_DIR).glob("*.md")) if fragments else []:
        if path.name not in NOT_FRAGMENTS:
            path.unlink()
            removed += 1
    if result == original and not removed:
        print("nothing to fold: CHANGELOG.md unchanged")
    else:
        print(f"folded {len(fragments)} fragment(s) into CHANGELOG.md; removed {removed} file(s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
