"""Contributor-facing docs may only recommend ``make`` targets that work.

``CONTRIBUTING.md`` and ``docs/developer-guide.md`` tell a contributor which ``make``
target to run. Two ways that instruction goes wrong, and both show up only when the
reader types it:

* the target is **disabled** on purpose: its recipe only prints a message and exits
  non-zero (``test-changed`` is one, because pytest-testmon cannot run on this suite);
* the target **does not exist** in the Makefile, so ``make`` answers
  ``No rule to make target``.

Disabled targets are derived from the Makefile's recipes, not named here, so the guard
keeps working when a target is re-enabled or a new one is disabled.

Every ``make <target>`` in a fenced block, a prose line starting with ``make``, or an
inline code span is checked against the Makefile. A mention of a disabled target is
exempt only when its own line says so (``disabled``, ``unusable``, ``removed``,
``no longer``, ``does not work``), so a sentence explaining why a target is gone passes
while ``Run `make test-changed` before pushing.`` fails. Fenced command lines are never
exempt.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
MAKEFILE = ROOT / "Makefile"
CONTRIBUTOR_DOCS = (ROOT / "CONTRIBUTING.md", ROOT / "docs" / "developer-guide.md")

# A rule header: a name at the start of a line, optionally several names, then a colon
# that is not the start of an assignment (``:=``) or a double colon (``::``).
_HEADER = re.compile(
    r"^([A-Za-z0-9_.][A-Za-z0-9_./%-]*(?:[ \t]+[A-Za-z0-9_./%-]+)*)[ \t]*:(?![=:])"
)
_RECIPE_PREFIX = re.compile(r"^[@+-]+\s*")
_LINE_ECHO = re.compile(r"^(?:echo|printf)\b")
# A command that fails: ``exit N`` (N non-zero), ``false`` or ``$(error ...)``, optionally
# followed by a shell comment. ``_LINE_FAILS`` finds it after ``;`` or ``&&`` too;
# ``_STANDALONE_FAIL`` only when it is the whole recipe line.
_FAIL_CMD = r"(?:exit\s+[1-9][0-9]*|false|\$\(error\b.*?)"
_LINE_FAILS = re.compile(rf"(?:^|;|&&)\s*{_FAIL_CMD}\s*(?:#.*)?$")
_STANDALONE_FAIL = re.compile(rf"^{_FAIL_CMD}\s*(?:#.*)?$")

_FENCE = re.compile(r"^\s*(?:```|~~~)")
_SPAN = re.compile(r"(`+)(.+?)\1")
_PROSE = re.compile(r"^\s*(?:>\s*|[-*+]\s+|\d+\.\s+)*(?:\$\s+)?(make(?:\s.*)?)$")
_SEPARATORS = re.compile(r"&&|\|\||[|;()]")
_PROMPT = re.compile(r"^\s*\$\s+")
_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_NEGATED = re.compile(r"disabled|unusable|removed|no longer|does not work", re.IGNORECASE)


@dataclass(frozen=True)
class MakeMention:
    line: int
    target: str
    #: ``fence`` (a code block line), ``prose`` (a line starting with ``make``) or
    #: ``span`` (an inline code span).
    context: str
    text: str


def _logical_lines(makefile: str) -> list[str]:
    return makefile.replace("\\\n", " ").splitlines()


def _rules(makefile: str) -> list[tuple[list[str], list[str]]]:
    """``(target names, recipe lines)`` for every rule header in *makefile*."""
    rules: list[tuple[list[str], list[str]]] = []
    recipe: list[str] | None = None
    for line in _logical_lines(makefile):
        if line.startswith("\t"):
            if recipe is not None:
                recipe.append(line[1:])
            continue
        if not line.strip() or line.startswith("#"):
            continue  # a comment line does not end the recipe that surrounds it
        header = _HEADER.match(line)
        if header is None:
            recipe = None
            continue
        recipe = []
        rules.append((header.group(1).split(), recipe))
    return rules


def defined_targets(makefile: str) -> frozenset[str]:
    """Every rule name in *makefile* that a user can run (special ``.NAME`` targets excluded)."""
    return frozenset(
        name for names, _ in _rules(makefile) for name in names if not name.startswith(".")
    )


def disabled_targets(makefile: str) -> frozenset[str]:
    """Rules whose recipe only prints and then fails.

    Every recipe line is an ``echo``/``printf`` line or a standalone failing command, and
    at least one line fails. Anything else in the recipe means the target does real work,
    so it is not disabled.
    """
    found: set[str] = set()
    for names, recipe in _rules(makefile):
        lines = [_RECIPE_PREFIX.sub("", raw.strip()) for raw in recipe if raw.strip()]
        lines = [line for line in lines if not line.startswith("#")]
        fails = [line for line in lines if _LINE_FAILS.search(line)]
        if fails and all(
            _LINE_ECHO.match(line) or _STANDALONE_FAIL.match(line) for line in lines
        ):
            found.update(name for name in names if not name.startswith("."))
    return frozenset(found)


def _strip_prompt(text: str) -> str:
    return _PROMPT.sub("", text).strip()


def _make_target(command: str) -> str | None:
    """The first target a ``make`` command names, or ``None`` if it is not a ``make`` call.

    Leading ``VAR=value`` assignments (``NOVA_TEST_WORKERS=8 make test-fast``), options
    (``-k``), later assignments and the values of ``-C``/``-f`` are skipped. A bare
    ``make`` names no target and returns ``None``.
    """
    words = command.split()
    while words and _ASSIGNMENT.match(words[0]):
        words.pop(0)
    if len(words) < 2 or words[0] != "make":
        return None
    index = 1
    while index < len(words):
        word = words[index]
        if word.startswith("#"):
            return None
        if word in ("-C", "-f"):
            index += 2
        elif word.startswith("-") or "=" in word:
            index += 1
        else:
            return word.rstrip(".,:;!?")
    return None


def make_mentions(markdown: str) -> list[MakeMention]:
    """Every ``make <target>`` in *markdown*, with where it sits."""
    mentions: list[MakeMention] = []
    in_fence = False
    for number, raw in enumerate(markdown.splitlines(), start=1):
        if _FENCE.match(raw):
            in_fence = not in_fence
            continue
        if in_fence:
            line = raw.strip()
            if line.startswith("#"):
                continue
            for segment in _SEPARATORS.split(line):
                target = _make_target(_strip_prompt(segment))
                if target is not None:
                    mentions.append(MakeMention(number, target, "fence", raw))
            continue
        prose = _PROSE.match(raw)
        if prose is not None:
            target = _make_target(prose.group(1))
            if target is not None:
                mentions.append(MakeMention(number, target, "prose", raw))
        for span in _SPAN.finditer(raw):
            target = _make_target(_strip_prompt(span.group(2)))
            if target is not None:
                mentions.append(MakeMention(number, target, "span", raw))
    return mentions


def violations(markdown: str, defined: frozenset[str], disabled: frozenset[str]) -> list[str]:
    """Problems in *markdown*: recommended disabled targets, and named targets that do not exist."""
    problems: list[str] = []
    for mention in make_mentions(markdown):
        command = f"make {mention.target}"
        explained = mention.context != "fence" and _NEGATED.search(mention.text) is not None
        if mention.target in disabled and not explained:
            problems.append(f"line {mention.line}: `{command}` is disabled in the Makefile")
        if mention.context in ("fence", "span") and mention.target not in defined:
            problems.append(f"line {mention.line}: `{command}` is not a Makefile target")
    return problems


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


SYNTHETIC_MAKEFILE = """\
VAR := value
.PHONY: gone works
gone:
\t@echo "gone is unusable here"
\t@exit 1

works:
\t@echo "works"
\t@true

silent:
\t@echo "prints only"

checked: prereq
\t@test -n "$(VAR)" || { echo "missing"; exit 2; }

onestep:
\t@echo "stopped"; exit 1
"""
SYN_DEFINED = frozenset({"gone", "works", "silent", "checked", "onestep"})
SYN_DISABLED = frozenset({"gone", "onestep"})


def test_the_parser_finds_disabled_rules_and_only_those() -> None:
    assert defined_targets(SYNTHETIC_MAKEFILE) == SYN_DEFINED
    assert disabled_targets(SYNTHETIC_MAKEFILE) == SYN_DISABLED


def test_a_column_zero_comment_does_not_end_a_recipe() -> None:
    makefile = 'commented:\n\t@echo "start"\n# a note between recipe lines\n\t@exit 1\n'
    assert disabled_targets(makefile) == {"commented"}


@pytest.mark.parametrize(
    ("recipe", "is_disabled"),
    [
        ('\t@echo "gone" && exit 1', True),  # conditional-looking, still unconditional
        ('\t@echo "gone"; exit 1 # comment', True),
        ("\t$(error gone is disabled)", True),
        ('\t@echo "gone"\n\t@false', True),
        ("\t@test -f x && exit 1", False),  # a real check, not a disabled rule
        ('\t@echo "x"', False),
        ("\t@exit 0", False),
    ],
)
def test_the_parser_recognises_each_failing_form(recipe: str, is_disabled: bool) -> None:
    makefile = f"gone:\n{recipe}\n"
    assert (disabled_targets(makefile) == {"gone"}) is is_disabled, recipe


FLAGGED_MARKDOWN = [
    "```bash\nmake gone\n```\n",
    "```bash\n$ make gone\n```\n",
    "```bash\nmake nonexistent\n```\n",
    "Run `make nonexistent` first.\n",
    "Run `make gone` before pushing.\n",
    "Run `NOVA_TEST_WORKERS=8 make nonexistent` now.\n",
    "make gone   # use something else\n",
]

PASSING_MARKDOWN = [
    "`make gone` is unusable, so use `make works`.\n",
    "`make gone` was removed; `make works` replaces it.\n",
    "```bash\n# make gone was removed\nmake works\n```\n",
    "```bash\nmake -C sub works\n```\n",
    "Force a count with `NOVA_TEST_WORKERS=8 make works`.\n",
    "The `make` command and `make works VAR=1` are fine.\n",
    "Makefiles are fine. We make a choice.\n",
]


def test_the_guard_flags_a_disabled_or_missing_recommendation() -> None:
    for markdown in FLAGGED_MARKDOWN:
        assert violations(markdown, SYN_DEFINED, SYN_DISABLED), markdown


def test_the_guard_passes_explanations_and_valid_commands() -> None:
    for markdown in PASSING_MARKDOWN:
        assert violations(markdown, SYN_DEFINED, SYN_DISABLED) == [], markdown


def test_the_real_makefile_has_a_disabled_target_to_guard_against() -> None:
    makefile = _read(MAKEFILE)
    disabled = disabled_targets(makefile)
    assert "test-changed" in disabled
    assert {"test-direct", "test-fast"} <= defined_targets(makefile)


def test_contributor_docs_recommend_only_working_make_targets() -> None:
    makefile = _read(MAKEFILE)
    defined = defined_targets(makefile)
    disabled = disabled_targets(makefile)
    for doc in CONTRIBUTOR_DOCS:
        markdown = _read(doc)
        assert any(m.context == "fence" for m in make_mentions(markdown)), doc.name
        assert any(m.context == "span" for m in make_mentions(markdown)), doc.name
        assert violations(markdown, defined, disabled) == [], doc.name


def test_a_disabled_target_injected_into_each_doc_is_flagged() -> None:
    makefile = _read(MAKEFILE)
    defined = defined_targets(makefile)
    disabled = disabled_targets(makefile)
    target = "test-changed"
    for doc in CONTRIBUTOR_DOCS:
        injected = _read(doc) + f"\n```bash\nmake {target}\n```\n"
        problems = violations(injected, defined, disabled)
        assert any(f"`make {target}` is disabled" in p for p in problems), doc.name
