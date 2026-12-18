# Copyright 2024 NovaFabric Contributors
# Apache-2.0 License
"""``scripts/fold-changelog.py``: changelog fragments fold into ``[Unreleased]`` without loss.

Every pull request used to edit the same lines of ``CHANGELOG.md``, so one merge made the
others conflict. A change now adds one file under ``changelog.d/`` and a maintainer folds them
into ``CHANGELOG.md`` at release time. What this holds the fold to:

* it is deterministic (same fragments, same bytes, whatever order they were created in);
* it loses nothing and duplicates nothing: every fragment body appears exactly once, every line
  already in ``[Unreleased]`` survives, and the released sections are not touched;
* a malformed fragment (unknown section, no front matter, empty or heading-bearing body, a bad
  file name, a stray file) is refused before anything is written;
* it is idempotent, and a tree with no fragments is left byte-for-byte alone;
* ``--check`` validates without writing; ``--version/--date`` cuts the release heading the way the
  release runbook does by hand.

The scripts under test touch only a temporary tree: no network, no repository file is written.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts" / "fold-changelog.py"
FRAGMENTS = REPO / "changelog.d"

PREAMBLE = """# Changelog

All notable changes are documented here.

"""

RELEASED = """## [0.9.0] - 2026-01-02

A summary paragraph, written by hand.

### Fixed

- **An old fix.** Kept as it was.
"""

EXISTING_UNRELEASED = """## [Unreleased]

### Security

- **Already pending.** An entry that was written straight into the changelog.
  It has a continuation line.
"""


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("fold_changelog", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["fold_changelog"] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def fold() -> ModuleType:
    return _load()


def _fragment(section: str | None, body: str) -> str:
    head = "" if section is None else f"---\nsection: {section}\n---\n\n"
    return head + body


def _tree(
    root: Path,
    fragments: dict[str, str],
    unreleased: str = "## [Unreleased]\n\n",
) -> Path:
    (root / "changelog.d").mkdir(parents=True, exist_ok=True)
    (root / "changelog.d" / "README.md").write_text("How fragments work.\n", encoding="utf-8")
    for name, text in fragments.items():
        (root / "changelog.d" / name).write_text(text, encoding="utf-8")
    (root / "CHANGELOG.md").write_text(PREAMBLE + unreleased + "\n" + RELEASED, encoding="utf-8")
    return root


def _changelog(root: Path) -> str:
    return (root / "CHANGELOG.md").read_text(encoding="utf-8")


def _left(root: Path) -> list[str]:
    return sorted(p.name for p in (root / "changelog.d").iterdir())


def _run(fold: ModuleType, root: Path, *args: str) -> int:
    return int(fold.main(["--root", str(root), *args]))


SAMPLE = {
    "zeta-fix.md": _fragment("Fixed", "- **Zeta is fixed.** Body of zeta.\n"),
    "alpha-fix.md": _fragment("Fixed", "- **Alpha is fixed.** Body of alpha.\n"),
    "new-flag.md": _fragment(
        "Added", "- **A new flag.** First line.\n  Continuation line.\n\n  A second paragraph.\n"
    ),
    "sec.md": _fragment("Security", "- **A security fix.** Body of sec.\n"),
    "gone.md": _fragment("Removed", "- **Something removed.** Body of gone.\n"),
}


# ---------------------------------------------------------------- the fold


def test_fold_is_deterministic_whatever_order_the_fragments_were_made_in(
    fold: ModuleType, tmp_path: Path
) -> None:
    a = _tree(tmp_path / "a", dict(SAMPLE))
    b = _tree(tmp_path / "b", dict(reversed(list(SAMPLE.items()))))
    assert _run(fold, a) == 0
    assert _run(fold, b) == 0
    assert _changelog(a) == _changelog(b)
    # Same input folded twice from scratch: the same bytes.
    c = _tree(tmp_path / "c", dict(SAMPLE))
    assert _run(fold, c) == 0
    assert _changelog(c).encode() == _changelog(a).encode()


def test_sections_come_in_keep_a_changelog_order_and_entries_in_slug_order(
    fold: ModuleType, tmp_path: Path
) -> None:
    root = _tree(tmp_path, dict(SAMPLE))
    assert _run(fold, root) == 0
    text = _changelog(root)
    heads = ("Added", "Changed", "Deprecated", "Removed", "Fixed", "Security")
    positions = [text.index(f"### {h}") for h in heads if f"### {h}" in text]
    assert positions == sorted(positions)
    assert text.index("### Added") < text.index("### Removed") < text.index("### Fixed")
    assert text.index("### Fixed") < text.index("### Security")
    assert text.index("Alpha is fixed") < text.index("Zeta is fixed"), "slug order within a section"
    assert "### Changed" not in text, "a section with no entry is not written"


def test_nothing_is_lost_or_duplicated(fold: ModuleType, tmp_path: Path) -> None:
    root = _tree(tmp_path, dict(SAMPLE), unreleased=EXISTING_UNRELEASED)
    before = _changelog(root)
    released_before = before[before.index("## [0.9.0]") :]
    assert _run(fold, root) == 0
    text = _changelog(root)

    for name, raw in SAMPLE.items():
        body = raw.split("---\n", 2)[2].strip("\n")
        assert text.count(body) == 1, f"{name}: the body must appear exactly once"
    for line in EXISTING_UNRELEASED.splitlines():
        if line.strip():
            assert text.count(line) == 1, f"a pre-existing [Unreleased] line was lost: {line!r}"
    assert text[text.index("## [0.9.0]") :] == released_before, "a released section changed"
    assert text.startswith(PREAMBLE)
    # The existing Security entry stays first in its section; the fragment follows it.
    assert text.index("Already pending") < text.index("A security fix")
    assert _left(root) == ["README.md"], "folded fragments are removed, the README stays"


def test_fold_is_idempotent(fold: ModuleType, tmp_path: Path) -> None:
    root = _tree(tmp_path, dict(SAMPLE), unreleased=EXISTING_UNRELEASED)
    assert _run(fold, root) == 0
    once = _changelog(root)
    assert _run(fold, root) == 0
    assert _changelog(root) == once
    assert _left(root) == ["README.md"]


def test_a_fold_interrupted_before_the_delete_does_not_duplicate_on_rerun(
    fold: ModuleType, tmp_path: Path
) -> None:
    root = _tree(tmp_path, dict(SAMPLE))
    assert _run(fold, root) == 0
    folded = _changelog(root)
    for name, text in SAMPLE.items():  # the fragments come back, as after a crash before unlink
        (root / "changelog.d" / name).write_text(text, encoding="utf-8")
    assert _run(fold, root) == 0
    assert _changelog(root) == folded
    assert _left(root) == ["README.md"]


def test_a_tree_without_fragments_is_left_byte_for_byte_alone(
    fold: ModuleType, tmp_path: Path
) -> None:
    odd = "## [Unreleased]\n\n### Fixed\n- tight list\n- no blank line between\n\n\n\n"
    root = _tree(tmp_path, {}, unreleased=odd)
    before = (root / "CHANGELOG.md").read_bytes()
    assert _run(fold, root) == 0
    assert (root / "CHANGELOG.md").read_bytes() == before
    assert _left(root) == ["README.md"]


def test_fragments_merge_into_an_existing_section_of_the_same_name(
    fold: ModuleType, tmp_path: Path
) -> None:
    unreleased = "## [Unreleased]\n\n### Fixed\n\n- **First.** Already here.\n"
    root = _tree(tmp_path, {"b.md": _fragment("Fixed", "- **Second.** From a fragment.\n")}, unreleased)
    assert _run(fold, root) == 0
    text = _changelog(root)
    assert text.count("### Fixed") == 2, "one in [Unreleased], one in the released section"
    assert text.index("First.") < text.index("Second.") < text.index("## [0.9.0]")


def test_a_section_outside_the_six_already_in_unreleased_is_kept(
    fold: ModuleType, tmp_path: Path
) -> None:
    unreleased = "## [Unreleased]\n\n### Highlights\n\n- **Kept.** Hand-written.\n"
    root = _tree(tmp_path, {"a.md": _fragment("Added", "- **New.** Body.\n")}, unreleased)
    assert _run(fold, root) == 0
    text = _changelog(root)
    assert "### Highlights" in text and "**Kept.** Hand-written." in text
    assert text.index("### Added") < text.index("### Highlights")


# ------------------------------------------------------- malformed fragments

BAD = {
    "unknown-section": _fragment("Improved", "- **Entry.** Body.\n"),
    "lower-case-section": _fragment("fixed", "- **Entry.** Body.\n"),
    "no-front-matter": "- **Entry.** Body, but no front matter.\n",
    "unterminated-front-matter": "---\nsection: Fixed\n\n- **Entry.** Body.\n",
    "no-section-key": "---\n---\n\n- **Entry.** Body.\n",
    "unknown-key": "---\nsection: Fixed\nsectoin: Fixed\n---\n\n- **Entry.** Body.\n",
    "empty-body": _fragment("Fixed", "\n\n"),
    "body-not-a-bullet": _fragment("Fixed", "Just a sentence.\n"),
    "heading-in-body": _fragment("Fixed", "- **Entry.** Body.\n\n### Sneaky\n\n- more\n"),
}


@pytest.mark.parametrize("case", sorted(BAD))
def test_a_malformed_fragment_is_refused_before_anything_is_written(
    fold: ModuleType, tmp_path: Path, case: str, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _tree(tmp_path, {"good.md": SAMPLE["sec.md"], "bad.md": BAD[case]})
    before = (root / "CHANGELOG.md").read_bytes()
    assert _run(fold, root) == 1
    assert (root / "CHANGELOG.md").read_bytes() == before, "nothing is written on a refusal"
    assert _left(root) == ["README.md", "bad.md", "good.md"], "no fragment is deleted on a refusal"
    assert "bad.md" in capsys.readouterr().err, "the message names the offending file"


def test_the_unknown_section_message_lists_the_valid_ones(
    fold: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _tree(tmp_path, {"bad.md": BAD["unknown-section"]})
    assert _run(fold, root) == 1
    err = capsys.readouterr().err
    assert "Improved" in err
    for name in ("Added", "Changed", "Deprecated", "Removed", "Fixed", "Security"):
        assert name in err


def test_a_heading_inside_a_code_fence_is_not_a_heading(fold: ModuleType, tmp_path: Path) -> None:
    fenced = "- **Entry.** Shows the format:\n\n```\n### Added\n```\n"
    root = _tree(tmp_path, {"fenced.md": _fragment("Changed", fenced)})
    assert _run(fold, root) == 0
    assert fenced.strip("\n") in _changelog(root)
    once = _changelog(root)
    (root / "changelog.d" / "more.md").write_text(SAMPLE["sec.md"], encoding="utf-8")
    assert _run(fold, root) == 0, "the fenced heading must not be read as a section on the next fold"
    assert once.count("### Added") == _changelog(root).count("### Added")


@pytest.mark.parametrize("name", ["Bad_Name.md", "has space.md", ".hidden.md", "x.markdown", "x.txt"])
def test_a_badly_named_or_stray_file_is_refused(
    fold: ModuleType, tmp_path: Path, name: str
) -> None:
    root = _tree(tmp_path, {name: SAMPLE["sec.md"]})
    assert _run(fold, root) == 1
    assert _run(fold, root, "--check") == 1


def test_a_subdirectory_in_the_fragment_folder_is_refused(fold: ModuleType, tmp_path: Path) -> None:
    root = _tree(tmp_path, {})
    (root / "changelog.d" / "nested").mkdir()
    assert _run(fold, root, "--check") == 1


def test_every_problem_is_reported_not_just_the_first(
    fold: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _tree(tmp_path, {"one.md": BAD["unknown-section"], "two.md": BAD["empty-body"]})
    assert _run(fold, root, "--check") == 1
    err = capsys.readouterr().err
    assert "one.md" in err and "two.md" in err


# -------------------------------------------------------------------- --check


def test_check_validates_without_writing(fold: ModuleType, tmp_path: Path) -> None:
    root = _tree(tmp_path, dict(SAMPLE))
    before = (root / "CHANGELOG.md").read_bytes()
    assert _run(fold, root, "--check") == 0
    assert (root / "CHANGELOG.md").read_bytes() == before
    assert _left(root) == sorted(["README.md", *SAMPLE])


def test_check_fails_on_a_malformed_fragment_and_still_writes_nothing(
    fold: ModuleType, tmp_path: Path
) -> None:
    root = _tree(tmp_path, {"bad.md": BAD["no-front-matter"]})
    before = (root / "CHANGELOG.md").read_bytes()
    assert _run(fold, root, "--check") == 1
    assert (root / "CHANGELOG.md").read_bytes() == before


def test_check_passes_on_an_empty_folder(fold: ModuleType, tmp_path: Path) -> None:
    assert _run(fold, _tree(tmp_path, {}), "--check") == 0


def test_check_fails_when_the_changelog_has_no_unreleased_heading(
    fold: ModuleType, tmp_path: Path
) -> None:
    root = _tree(tmp_path, dict(SAMPLE))
    (root / "CHANGELOG.md").write_text(PREAMBLE + RELEASED, encoding="utf-8")
    assert _run(fold, root, "--check") == 2
    assert _run(fold, root) == 2
    assert _left(root) == sorted(["README.md", *SAMPLE]), "nothing is deleted when the fold fails"


# ----------------------------------------------------- --version / --date cut


def test_version_and_date_cut_the_release_heading_like_the_runbook(
    fold: ModuleType, tmp_path: Path
) -> None:
    root = _tree(tmp_path, dict(SAMPLE), unreleased=EXISTING_UNRELEASED)
    assert _run(fold, root, "--version", "0.10.0", "--date", "2026-02-03") == 0
    text = _changelog(root)
    assert text.index("## [Unreleased]\n\n## [0.10.0] - 2026-02-03\n") > 0
    assert text.index("## [0.10.0] - 2026-02-03") < text.index("Already pending")
    assert text.index("A security fix") < text.index("## [0.9.0]")
    assert text.count("## [Unreleased]") == 1
    assert _left(root) == ["README.md"]


def test_a_cut_without_fragments_still_cuts_what_is_in_unreleased(
    fold: ModuleType, tmp_path: Path
) -> None:
    root = _tree(tmp_path, {}, unreleased=EXISTING_UNRELEASED)
    assert _run(fold, root, "--version", "0.10.0", "--date", "2026-02-03") == 0
    assert "## [0.10.0] - 2026-02-03\n\n### Security" in _changelog(root)


@pytest.mark.parametrize(
    "args",
    [
        ("--version", "0.10.0"),
        ("--date", "2026-02-03"),
        ("--version", "v0.10.0", "--date", "2026-02-03"),
        ("--version", "0.10", "--date", "2026-02-03"),
        ("--version", "0.10.0", "--date", "2026-02-30"),
        ("--version", "0.10.0", "--date", "03-02-2026"),
        ("--version", "0.9.0", "--date", "2026-02-03"),
    ],
    ids=["no-date", "no-version", "v-prefix", "two-parts", "bad-day", "wrong-format", "already-there"],
)
def test_a_cut_with_bad_arguments_is_refused_and_writes_nothing(
    fold: ModuleType, tmp_path: Path, args: tuple[str, ...]
) -> None:
    root = _tree(tmp_path, dict(SAMPLE))
    before = (root / "CHANGELOG.md").read_bytes()
    assert _run(fold, root, *args) != 0
    assert (root / "CHANGELOG.md").read_bytes() == before
    assert _left(root) == sorted(["README.md", *SAMPLE])


def test_a_cut_of_an_empty_unreleased_is_refused(fold: ModuleType, tmp_path: Path) -> None:
    root = _tree(tmp_path, {})
    before = (root / "CHANGELOG.md").read_bytes()
    assert _run(fold, root, "--version", "0.10.0", "--date", "2026-02-03") == 2
    assert (root / "CHANGELOG.md").read_bytes() == before


def test_check_with_a_version_does_not_cut(fold: ModuleType, tmp_path: Path) -> None:
    root = _tree(tmp_path, dict(SAMPLE))
    before = (root / "CHANGELOG.md").read_bytes()
    assert _run(fold, root, "--check", "--version", "0.10.0", "--date", "2026-02-03") == 0
    assert (root / "CHANGELOG.md").read_bytes() == before
    assert _run(fold, root, "--check", "--version", "0.9.0", "--date", "2026-02-03") != 0


# ------------------------------------------------- the repository's own tree


def test_the_repositorys_own_fragments_are_valid(fold: ModuleType) -> None:
    assert FRAGMENTS.is_dir(), "changelog.d/ is missing"
    assert (FRAGMENTS / "README.md").is_file()
    assert _run(fold, REPO, "--check") == 0


def test_the_readme_documents_the_format(fold: ModuleType) -> None:
    text = (FRAGMENTS / "README.md").read_text(encoding="utf-8")
    for section in ("Added", "Changed", "Deprecated", "Removed", "Fixed", "Security"):
        assert section in text
    assert "section:" in text and "scripts/fold-changelog.py" in text
    assert "--check" in text and "--version" in text


def test_the_contributor_surfaces_point_at_the_fragments() -> None:
    for rel in ("CONTRIBUTING.md", ".github/PULL_REQUEST_TEMPLATE.md"):
        text = (REPO / rel).read_text(encoding="utf-8")
        assert "changelog.d" in text, f"{rel} still sends contributors to edit CHANGELOG.md"
    release = (REPO / "docs" / "release-process.md").read_text(encoding="utf-8")
    assert "scripts/fold-changelog.py" in release
    assert release.index("fold-changelog.py") < release.index("## 7. Commit and tag")
    guide = (REPO / "docs" / "developer-guide.md").read_text(encoding="utf-8")
    assert "Changelog fragments" in guide and "changelog.d" in guide


# ------------------------------------------- the helper the other guards use


def test_the_guard_helper_reads_the_changelog_and_every_fragment(tmp_path: Path) -> None:
    import _changelog

    root = _tree(tmp_path, {"a.md": SAMPLE["sec.md"], "z.md": SAMPLE["gone.md"]})
    texts = _changelog.changelog_texts(root)
    assert texts[0] == _changelog_text(root)
    assert any("A security fix" in t for t in texts[1:])
    assert any("Something removed" in t for t in texts[1:])
    assert not any("How fragments work" in t for t in texts), "the README is not an entry"
    assert _changelog.changelog_text(root).count("A security fix") == 1
    assert [t for t in _changelog.changelog_sections(root) if "Something removed" in t]


def _changelog_text(root: Path) -> str:
    return (root / "CHANGELOG.md").read_text(encoding="utf-8")


def test_the_guard_helper_works_without_a_fragment_folder(tmp_path: Path) -> None:
    import _changelog

    (tmp_path / "CHANGELOG.md").write_text("# Changelog\n", encoding="utf-8")
    assert _changelog.changelog_texts(tmp_path) == ["# Changelog\n"]
