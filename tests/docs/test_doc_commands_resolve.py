"""Every ``nova …`` invocation in the user-facing docs resolves against the real CLI.

``test_cli_reference_coverage`` proves the *other* direction — every registered
command is mentioned somewhere. Nothing proved that what the docs tell a reader
to type actually exists. On 2026-10-08 this check found 54 invocations that did
not — ``nova promote direct --actor``, ``nova api-proxy --port``,
``nova evidence export``, ``nova eval <name@version>``, whole reference sections
written against an earlier interface — each of which a reader copying it gets
``No such command`` or ``No such option`` for, on the first keystroke.

What this checks, for every ``nova`` (or ``novafabric``) invocation found in a
fenced code block or an inline code span:

1. each sub-command word resolves, group by group, against the Typer/Click tree
   imported from :mod:`novafabric.cli.main`;
2. each ``--flag`` / ``-f`` handed to the resolved command is one of that
   command's declared options (``--help`` always is).

A command line in a shell block is also handed to that command's own argument parser
(no callback runs): a missing or extra argument, a missing required option, an option
without its value, and a value outside a typed option's choices or range are findings.
So is an option line that a missing ``\\`` cuts off from its command. A line that is a
synopsis (``[--flag X]``, ``...``) is not a command line and is skipped there.

What it deliberately does not check: argument arity in prose and synopses, the value of
an option that takes any string, and anything after a ``--`` separator or after the first
positional of a pass-through command such as ``nova capture`` — those flags belong to the
wrapped program, not to ``nova``.

Scope: ``README.md``, ``llms.txt``, ``examples/**/*.md``, ``docs/**/*.md`` except
``docs/releases/**``, and the how-to guides kept beside what they document:
``.github/actions/**/*.md``, ``integrations/**/*.md`` and ``deploy/**/README*.md``.
Historical release notes describe the CLI as it was on the day they shipped
and stay historical, as does ``CHANGELOG.md`` (not scanned).

An invocation that is *intentionally* not runnable (a planned command, or a
sentence saying a command does not exist) goes in :data:`ALLOWLIST` with a
reason. The entry only holds while the prose around it still carries that label,
and an entry that no longer matches anything fails the suite, so the list cannot
rot or quietly excuse a real instruction.
"""

from __future__ import annotations

import ast
import enum
import re
import shlex
import typing
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from novafabric.cli.introspect import root_command, subcommands

REPO_ROOT = Path(__file__).resolve().parents[2]

_PLANNED = "labelled planned / future design in the same sentence (docs honesty rule)"
_ABSENT = "the sentence states that this command or flag does not exist"

#: (path relative to the repo root, invocation text) -> why it is not a doc bug.
#: An entry excuses a finding only while the surrounding prose still carries an
#: honesty label (:data:`_HONESTY`) — so re-adding the same invocation to that
#: file as a plain instruction fails again. Every entry must also still match a
#: finding (see the stale-entry test below).
ALLOWLIST: dict[tuple[str, str], str] = {
    ("docs/cli-reference.md", "nova memstore mutation show|verify"): _PLANNED,
    ("docs/cli-reference.md", "nova lineage memstore"): _PLANNED,
    ("docs/cli-reference.md", "nova replay --check-equivalence"): _ABSENT,
    ("docs/cli-reference.md", "nova assure-baseline list"): _PLANNED,
    ("docs/cli-reference.md", "nova federate"): _PLANNED,
    ("docs/cli-reference.md", "nova trust-anchor add"): _PLANNED,
    ("docs/cli-reference.md", "nova embodied sensors|actuation|verify"): _PLANNED,
    ("docs/cli-reference.md", "nova export-dssad"): _PLANNED,
    ("docs/cli-reference.md", "nova lineage embodied"): _PLANNED,
    ("docs/cli-reference.md", "nova preserve"): _PLANNED,
    ("docs/cli-reference.md", "nova fixity"): _PLANNED,
    ("docs/cli-reference.md", "nova export-preservation"): _PLANNED,
    (
        "docs/cli-reference.md",
        "nova settlement bind|show|verify|reconcile|finality|reversals",
    ): _PLANNED,
    ("docs/cli-reference.md", "nova dispute"): _PLANNED,
    ("docs/cli-reference.md", "nova export-settlement"): _PLANNED,
    ("docs/cli-reference.md", "nova policy budget set|list|show"): _PLANNED,
    ("docs/dashboard.md", "nova policy check"): _ABSENT,
    ("docs/dashboard.md", "nova store status"): _ABSENT,
    ("docs/dashboard.md", "nova db status"): _ABSENT,
    ("docs/dashboard.md", "nova eval <name@version>"): _ABSENT,
    ("docs/frontier-safety.md", "nova safety verify"): _PLANNED,
    ("docs/integrations/writing-a-hook-plugin.md", "nova plugins list / disable / enable"): (
        _ABSENT
    ),
    ("docs/ops/cluster-scale-migration.md", "nova lineage store"): _ABSENT,
    ("docs/ops/data-residency.md", "nova lineage --jurisdiction"): _PLANNED,
    ("docs/ops/data-residency.md", "nova storage relocate"): _PLANNED,
    ("docs/ops/server-deployment.md", "nova server issue-scim-token"): _PLANNED,
}

#: Prose that marks an invocation as not runnable today, searched in the three
#: lines before and two after it (a planned list often wraps across lines).
_HONESTY = re.compile(
    r"planned|future design|future work|not yet|not implemented|not in this slice"
    r"|do(es)? not exist|there is no|no direct cli|no `nova",
    re.IGNORECASE,
)

_PROGRAMS = frozenset({"nova", "novafabric"})
_WORD = re.compile(r"^[a-z][a-z0-9_-]*$")
_SHORT_FLAG = re.compile(r"^-[A-Za-z]$")
_LONG_FLAG = re.compile(r"^--[a-z0-9][a-z0-9-]*$")
#: A token standing in for a sub-command rather than naming one.
_PLACEHOLDER = re.compile(r"^([<\[{$]|\.\.\.|…|[A-Z][A-Z0-9_-]*$)")
_FENCE = re.compile(r"^\s*(```+|~~~+)")
_INLINE_CODE = re.compile(r"(`+)(.+?)\1")
_SUBSHELL = re.compile(r"\$\([^()]*\)")
#: A preceding token that makes the next ``nova`` a name, not the program:
#: a compose service / Helm release (``docker compose exec nova sh``,
#: ``helm install nova …``) or an option value (``--keyring novafabric``).
_SHORT_FLAGS = re.compile(r"^-[A-Za-z]+$")
_NAME_CONTEXT = frozenset(
    {"exec", "logs", "restart", "stop", "start", "up", "rm", "install", "upgrade"}
)
#: Tokens that end one shell command: pipes, redirects, separators, comments.
_STOP = re.compile(r"^(\||\|\||&&|;|&|>|>>|2>|2>&1|<|#.*|\)|`)$")


@dataclass(frozen=True)
class Invocation:
    path: str
    line: int
    text: str
    tokens: tuple[str, ...]


def scanned_files() -> list[Path]:
    files = [REPO_ROOT / "README.md", REPO_ROOT / "llms.txt"]
    releases = REPO_ROOT / "docs" / "releases"
    files += sorted(
        p for p in (REPO_ROOT / "docs").rglob("*.md") if releases not in p.parents
    )
    # The examples are the one tree a reader copies verbatim, so their READMEs
    # are held to the same bar as the docs.
    files += sorted((REPO_ROOT / "examples").rglob("*.md"))
    # How-to guides that live next to what they document rather than under
    # docs/: the GitHub Action's README, the integration packages (the Claude
    # Code plugin and its skills) and the deployment READMEs. A reader copies
    # their commands just as verbatim.
    files += sorted((REPO_ROOT / ".github" / "actions").rglob("*.md"))
    files += sorted(
        p for p in (REPO_ROOT / "integrations").rglob("*.md") if "node_modules" not in p.parts
    )
    files += sorted((REPO_ROOT / "deploy").rglob("README*.md"))
    return [p for p in files if p.is_file()]


def _tokenize(text: str) -> list[str]:
    text = text.strip()
    if text.startswith("$ "):
        text = text[2:]
    # A command substitution is an argument value, not more `nova` flags.
    text = _SUBSHELL.sub("SUBSHELL", text)
    try:
        tokens = shlex.split(text, comments=False, posix=True)
    except ValueError:  # unbalanced quote in a prose-ish span
        tokens = text.split()
    for index, token in enumerate(tokens):
        if token.startswith("#"):  # shell comment: prose, not a command
            return tokens[:index]
    return tokens


def _invocations_in(tokens: list[str]) -> Iterator[tuple[str, ...]]:
    """Every ``nova …`` sub-sequence of a tokenized command line."""
    for index, token in enumerate(tokens):
        if token not in _PROGRAMS:
            continue
        # Step back over short flags: `docker compose exec -T nova cat …`.
        back = index - 1
        while back >= 0 and _SHORT_FLAGS.match(tokens[back]):
            back -= 1
        before = tokens[back] if back >= 0 else ""
        previous = tokens[index - 1] if index else ""
        if before in _NAME_CONTEXT or previous.startswith("--"):
            continue
        rest = tokens[index + 1 :]
        # `helm install nova ./chart`, a bare mention, `nova` as a release
        # name: only treat it as an invocation when a command word or an
        # option follows.
        if rest and (_WORD.match(rest[0]) or rest[0].startswith("-")):
            yield tuple(rest)


def extract(path: Path, text: str) -> Iterator[Invocation]:
    """Yield invocations from fenced blocks and inline code spans of ``text``."""
    rel = path.relative_to(REPO_ROOT).as_posix() if path.is_absolute() else str(path)
    in_fence = False
    fence_marker = ""
    pending: list[str] = []
    pending_start = 0
    for lineno, raw in enumerate(text.splitlines(), start=1):
        fence = _FENCE.match(raw)
        if fence:
            marker = fence.group(1)
            if not in_fence:
                in_fence, fence_marker = True, marker[0] * 3
                continue
            if marker.startswith(fence_marker):
                in_fence, pending = False, []
                continue
        if in_fence:
            if not pending:
                pending_start = lineno
            stripped = raw.rstrip()
            if stripped.endswith("\\"):
                pending.append(stripped[:-1])
                continue
            pending.append(stripped)
            logical = " ".join(pending)
            pending = []
            for tokens in _invocations_in(_tokenize(logical)):
                yield Invocation(rel, pending_start, logical.strip(), tokens)
            continue
        for match in _INLINE_CODE.finditer(raw):
            span = match.group(2)
            for tokens in _invocations_in(_tokenize(span)):
                yield Invocation(rel, lineno, span.strip(), tokens)


def _option_names(command: Any) -> set[str]:
    names = set()
    for param in getattr(command, "params", []):
        names.update(getattr(param, "opts", []))
        names.update(getattr(param, "secondary_opts", []))
    settings = getattr(command, "context_settings", None) or {}
    names.update(settings.get("help_option_names", ["--help"]))
    return names


def _takes_value(command: Any, flag: str) -> bool:
    for param in getattr(command, "params", []):
        if flag in getattr(param, "opts", []) or flag in getattr(
            param, "secondary_opts", []
        ):
            return not (getattr(param, "is_flag", False) or getattr(param, "count", False))
    return False


def _candidate_flags(token: str) -> list[str]:
    """Normalise a doc token to the option name(s) it names, or ``[]``."""
    token = token.strip("[](),;…")
    token = token.split("=", 1)[0]
    parts = re.split(r"[/|]", token)
    if len(parts) > 1 and all(p.startswith("-") for p in parts):
        return [p for p in parts if _LONG_FLAG.match(p) or _SHORT_FLAG.match(p)]
    if _LONG_FLAG.match(token) or _SHORT_FLAG.match(token):
        return [token]
    return []


def problems_for(tokens: tuple[str, ...], root: Any) -> list[str]:
    """Resolve one invocation; return human-readable problems (empty = fine)."""
    command, path = root, ["nova"]
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if _STOP.match(token):
            return []
        children: Mapping[str, Any] | None = subcommands(command)
        if children is None:
            break
        if token.lstrip("[(").startswith("-"):
            for flag in _candidate_flags(token):
                if flag not in _option_names(command):
                    return [f"unknown option {flag} for {' '.join(path)}"]
            flags = _candidate_flags(token)
            if "=" not in token and len(flags) == 1 and _takes_value(command, flags[0]):
                index += 1
            index += 1
            continue
        token = token.rstrip(",.;:")  # prose punctuation: `nova seal verify,`
        if not _WORD.match(token):
            alternatives = re.split(r"[|/]", token)
            if len(alternatives) > 1 and all(_WORD.match(a) for a in alternatives):
                # `nova seal verify|log`, `nova backup create/verify`:
                # shorthand for several commands, and every one must be real.
                return [
                    f"unknown command {' '.join([*path, alt])}"
                    for alt in alternatives
                    if alt not in children
                ]
            if _PLACEHOLDER.match(token) and "@" not in token:
                # <command>, COMMAND, …, $SUB stand in for a sub-command. An
                # `@` makes it an asset reference (`nova eval <name@version>`),
                # which can never be one.
                return []
            # `nova eval my-agent@v1`: a literal argument where a sub-command
            # must go is a real defect, not a placeholder.
            return [f"unknown command {' '.join([*path, token])}"]
        if token not in children:
            return [f"unknown command {' '.join([*path, token])}"]
        command = children[token]
        path.append(token)
        index += 1
    else:
        return []

    settings = getattr(command, "context_settings", None) or {}
    pass_through = settings.get("allow_interspersed_args") is False
    known = _option_names(command)
    found: list[str] = []
    for token in tokens[index:]:
        if _STOP.match(token) or token == "--":
            break
        bare = token.lstrip("[(")
        if bare.startswith("-") and len(bare) > 1 and not bare[1].isdigit():
            for flag in _candidate_flags(token):
                if flag not in known:
                    found.append(f"unknown option {flag} for {' '.join(path)}")
        elif pass_through:
            break
    return found


#: (path, line, invocation text, problem, surrounding prose)
Finding = tuple[str, int, str, str, str]


def collect_problems() -> tuple[list[Finding], int]:
    root = root_command()
    found: list[Finding] = []
    count = 0
    for path in scanned_files():
        text = path.read_text(encoding="utf-8")
        lines = text.splitlines()
        for inv in extract(path, text):
            count += 1
            window = lines[max(0, inv.line - 4) : inv.line + 2]
            context = " ".join(line.lstrip("> ").strip() for line in window)
            for problem in problems_for(inv.tokens, root):
                found.append((inv.path, inv.line, inv.text, problem, context))
    return found, count


@pytest.fixture(scope="module")
def scan() -> tuple[list[Finding], int]:
    return collect_problems()


def test_the_scan_is_not_vacuous(scan: tuple[list[Finding], int]) -> None:
    """Guard the guard: an extractor that finds nothing passes trivially."""
    _, count = scan
    assert count > 500, f"only {count} `nova` invocations extracted from the docs"


@pytest.mark.parametrize(
    "guide",
    [
        ".github/actions/capture/README.md",
        "integrations/claude-plugin/README.md",
        "deploy/helm/novafabric/README.md",
    ],
)
def test_how_to_guides_outside_docs_are_scanned(guide: str) -> None:
    """A guide kept beside its code is held to the same bar as docs/."""
    scanned = {p.relative_to(REPO_ROOT).as_posix() for p in scanned_files()}
    assert guide in scanned


@pytest.mark.parametrize(
    ("snippet", "expected"),
    [
        ("```bash\nnova db status\n```", "unknown command nova db status"),
        ("Run `nova policy check` first.", "unknown command nova policy check"),
        ("```bash\nnova doctor --check-everything\n```", "unknown option --check-everything"),
        ("`nova api-proxy --port 9900`", "unknown option --port"),
        ("```bash\nnova eval my-agent@1.0.0\n```", "unknown command nova eval my-agent@1.0.0"),
        ("```bash\nnova seal bypass X [--valid-hours N]\n```", "unknown option --valid-hours"),
        ("`nova backup create/restore`", "unknown command nova backup restore"),
        (
            "```bash\ndocker compose exec -T nova nova db status\n```",
            "unknown command nova db status",
        ),
    ],
)
def test_the_checker_rejects_known_drift(snippet: str, expected: str) -> None:
    """Shapes the 2026-10-08 scan flagged; the checker must still see each one."""
    root = root_command()
    problems = [
        p
        for inv in extract(Path("synthetic.md"), snippet)
        for p in problems_for(inv.tokens, root)
    ]
    assert any(expected in p for p in problems), problems


@pytest.mark.parametrize(
    "snippet",
    [
        "```bash\nnova capture -- python train.py --epochs 3\n```",
        "```bash\nnova capture python train.py --epochs 3\n```",
        "```bash\nnova validate $RUN | jq .\n```",
        "`nova --version`",
        "`nova <command> --help`",
        "```bash\nhelm install nova ./deploy/helm/novafabric\n```",
        "```bash\ndocker compose exec nova sh -c 'echo ok'\n```",
        "```bash\ndocker compose exec -T nova cat /data/nova/.serve-token\n```",
        "```bash\ndocker compose exec -T nova nova verify /data/capsules/X\n```",
        "```bash\n# the run id nova printed\n```",
        "`nova backup create/verify`",
        "`nova classify run --biometrics --no-affects-rights`",
    ],
)
def test_the_checker_accepts_valid_shapes(snippet: str) -> None:
    root = root_command()
    problems = [
        p
        for inv in extract(Path("synthetic.md"), snippet)
        for p in problems_for(inv.tokens, root)
    ]
    assert problems == []


def test_every_documented_invocation_resolves(scan: tuple[list[Finding], int]) -> None:
    found, _ = scan
    unexplained = [
        f"{path}:{line}: {problem}   <- {text}"
        for path, line, text, problem, context in found
        if (path, text) not in ALLOWLIST or not _HONESTY.search(context)
    ]
    assert not unexplained, (
        f"{len(unexplained)} documented `nova` invocation(s) do not match the "
        "real CLI (check `nova <cmd> --help`; fix the doc, or label a genuinely "
        "planned command per the docs honesty rule and add it to ALLOWLIST with "
        "a reason):\n" + "\n".join(unexplained)
    )


def test_allowlist_entries_are_still_needed(scan: tuple[list[Finding], int]) -> None:
    found, _ = scan
    live = {(path, text) for path, _, text, _, _ in found}
    stale = sorted(set(ALLOWLIST) - live)
    assert not stale, f"ALLOWLIST entries that match nothing any more: {stale}"

# ---------------------------------------------------------------------------
# Shell blocks: the command line as a whole, through the command's own parser.
# ---------------------------------------------------------------------------

_SHELL_FENCE = re.compile(r"^\s*(```+|~~~+)(bash|sh|shell|console)\s*$")
#: ``nova`` in command position: after a prompt, variable assignments, or ``uv run``.
_COMMAND_LINE = re.compile(r"^\s*(?:\$ )?(?:[A-Z_]+=\S* +)*(?:uv run )?(?:nova|novafabric) ")
_OPTION_LINE = re.compile(r"^\s+--?[a-zA-Z]")
#: Not a literal value: ``<x>``, ``$X``, ``[..]``, ``a|b``, ``…``, ``FILE``.
_NOT_LITERAL = re.compile(r"[<>\[\]{}|$…]|\.\.\.|SUBSHELL|^[A-Z][A-Z0-9_-]*$")


def shell_lines(text: str) -> Iterator[tuple[int, str]]:
    """``(line number, logical line)`` of every shell block, continuations joined."""
    marker = ""
    pending: list[str] = []
    start = 0
    for lineno, raw in enumerate(text.splitlines(), start=1):
        if not marker:
            opened = _SHELL_FENCE.match(raw)
            marker = opened.group(1) if opened else ""
            continue
        if raw.strip().startswith(marker):
            marker, pending = "", []
            continue
        if not pending:
            start = lineno
        line = raw.rstrip()
        if line.endswith("\\"):
            pending.append(line[:-1])
            continue
        yield start, " ".join([*pending, line])
        pending = []


def _value_problem(param: Any, value: str) -> str | None:
    """Why *value* cannot be given to a typed option; ``None`` when it can."""
    # typer's record of the declared annotation, with ``list[X]`` / ``X | None`` unwrapped.
    descriptor = getattr(param, "type_descriptor", None)
    kind = getattr(descriptor, "annotation", None)
    while typing.get_origin(kind) not in (None, typing.Literal):
        kind = next(a for a in typing.get_args(kind) if a is not type(None))
    choices: list[str] = []
    if isinstance(kind, type) and issubclass(kind, enum.Enum):
        choices = [str(member.value) for member in kind]
    elif typing.get_origin(kind) is typing.Literal:
        choices = [str(choice) for choice in typing.get_args(kind)]
    if choices:
        if getattr(getattr(descriptor, "parameter_info", None), "case_sensitive", True) is False:
            value, choices = value.lower(), [choice.lower() for choice in choices]
        return None if value in choices else f"{value!r} is not one of {choices}"
    if kind in (int, float):
        try:
            number = kind(value)
        except ValueError:
            return f"{value!r} is not {kind.__name__}"
        low, high = getattr(param, "min", None), getattr(param, "max", None)
        if (low is not None and number < low) or (high is not None and number > high):
            return f"{value} is out of range"
    return None


def usage_problems(line: str, root: Any) -> list[str]:
    """What the command's own parser refuses in one shell line (empty = nothing)."""
    if not _COMMAND_LINE.match(line):
        return []
    try:
        shlex.split(line)
    except ValueError:  # a quoted argument that runs over several lines
        return []
    tokens = _tokenize(line)
    tokens = tokens[next(i for i, t in enumerate(tokens) if t in _PROGRAMS) + 1 :]
    command, path = root, ["nova"]
    while tokens and tokens[0] in (subcommands(command) or {}):
        command = (subcommands(command) or {})[tokens[0]]
        path.append(tokens.pop(0))
    if subcommands(command) is not None:  # a group, or a name the other check reports
        return []
    args: list[str] = []
    for token in tokens:
        if _STOP.match(token) or re.match(r"^\d?>", token):
            break
        args.append(token.removesuffix(";"))
        if token.endswith(";"):
            break
    if "--help" in args or any(a.startswith("[") or a in ("...", "…") for a in args):
        return []
    name = " ".join(path)
    context = command.context_class(command, info_name=name, **(command.context_settings or {}))
    try:
        values, extra, _ = command.make_parser(context).parse_args(list(args))
    except Exception as exc:  # noqa: BLE001 -- click and typer raise their own usage errors
        return [f"{name}: {getattr(exc, 'message', exc)}"]
    found = []
    if extra and not context.allow_extra_args:
        found.append(f"{name}: extra argument {' '.join(extra)}")
    for param in command.params:
        value = values.get(param.name)
        given = value if isinstance(value, (list, tuple)) else [value]
        literal = [v for v in given if isinstance(v, str)]
        if param.required and not literal and not getattr(param, "envvar", None):
            found.append(f"{name}: missing {param.opts[0]}")
        for one in literal:
            problem = None if _NOT_LITERAL.search(one) else _value_problem(param, one)
            if problem:
                found.append(f"{name}: {param.opts[0]} {problem}")
    return found


def shell_problems(text: str, root: Any) -> list[tuple[int, str]]:
    """``(line number, problem)`` for every shell block of *text*."""
    found: list[tuple[int, str]] = []
    after_nova = False
    for lineno, line in shell_lines(text):
        if after_nova and _OPTION_LINE.match(line):
            found.append((lineno, f"option line not joined to its command: {line.strip()}"))
            continue
        after_nova = bool(_COMMAND_LINE.match(line))
        found += [(lineno, problem) for problem in usage_problems(line, root)]
    return found


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("nova hold list", "missing registry"),
        ("nova collector rebuild --stream NOVA_EVIDENCE", "missing --target"),
        ("nova validate a b", "extra argument b"),
        ("nova lineage replay-chain r1 --output xml", "'xml' is not one of"),
        ("nova lineage provenance r1 --depth deep", "'deep' is not int"),
        ("nova replay c --mode mocked \\\n  --allow-readonly  # a\n  --allow-mutating", "not joined"),
    ],
)
def test_the_usage_check_rejects_a_command_that_cannot_run(line: str, expected: str) -> None:
    found = shell_problems(f"```bash\n{line}\n```", root_command())
    assert any(expected in problem for _, problem in found), found


@pytest.mark.parametrize(
    "text",
    [
        "```bash\nnova hold list [REGISTRY]\n```",
        "```bash\nnova validate $RUN; echo $?\n```",
        "```bash\nnova replay <capsule> \\\n  --mode mocked\n```",
        "```bash\nnova capture -- python train.py --epochs three\n```",
        "```bash\nnova lineage replay-chain r1 --output text|json\n```",
        "```\nnova hold list\n```",
    ],
)
def test_the_usage_check_accepts_what_a_reader_can_run(text: str) -> None:
    assert shell_problems(text, root_command()) == []


def test_every_shell_block_command_parses() -> None:
    root = root_command()
    commands = 0
    found: list[str] = []
    for path in scanned_files():
        text = path.read_text(encoding="utf-8")
        commands += sum(bool(_COMMAND_LINE.match(line)) for _, line in shell_lines(text))
        rel = path.relative_to(REPO_ROOT).as_posix()
        found += [f"{rel}:{line}: {problem}" for line, problem in shell_problems(text, root)]
    assert commands > 500, f"only {commands} `nova` command lines found in shell blocks"
    assert not found, (
        f"{len(found)} documented command line(s) are refused by their own command:\n"
        + "\n".join(found)
    )


#: A whole command in a string or JSX text: one line that starts with ``nova``, or one in backticks.
_IN_BACKTICKS = re.compile(r"`(nova [^`\n]+)`")
_IN_JSX = re.compile(r"""(?:["'`>]|\$ )(nova [a-z][^"'`<\n]*)""")


def _messages_in(python: str) -> Iterator[str]:
    """Commands in backticks in the strings a program can print; docstrings are left out."""
    tree = ast.parse(python)
    docstrings = {
        id(node.value) for node in ast.walk(tree) if isinstance(node, ast.Expr)
    }
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and id(node) not in docstrings
        ):
            yield from _IN_BACKTICKS.findall(node.value)


def _command_problems(command: str, root: Any) -> list[str]:
    # A `{…}` is a value; what follows an escaped backtick, a dash or an open `{` is not command.
    text = re.sub(r"\$?\{[^}]*\}", "VALUE", command)
    text = re.split(r"\\| —|\{", text)[0]
    if "*" in text:  # `nova export-*` names a family
        return []
    return problems_for(tuple(text.split()[1:]), root)


def test_the_message_scan_finds_a_command_that_does_not_exist() -> None:
    root = root_command()
    (found,) = _messages_in('"""`nova nothing`"""\nx = "set it and run `nova cost ingest`"')
    assert _command_problems(found, root)
    (found,) = _IN_JSX.findall('<Row cmd="nova server flush-jwks-cache --server-url <url>" />')
    assert _command_problems(found, root)
    (found,) = _IN_JSX.findall('<Row cmd="nova server flush-jwks-cache --server <url>" />')
    assert not _command_problems(found, root)
    (found,) = _IN_JSX.findall("x={`nova promote ${a.name}@${a.version} --to staging`}")
    assert _command_problems(found, root)
    (found,) = _IN_JSX.findall("x={`nova promote direct ${a.name}@${a.version} --to staging`}")
    assert not _command_problems(found, root)


def test_messages_and_dashboard_name_real_commands() -> None:
    root = root_command()
    repo = Path(__file__).resolve().parents[2]
    seen, bad = 0, []
    for path in sorted((repo / "src" / "novafabric").rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        for command in _messages_in(text) if "`nova " in text else ():
            seen += 1
            bad += [f"{path.relative_to(repo)}: {p}" for p in _command_problems(command, root)]
    for path in sorted((repo / "ui" / "dashboard" / "src").rglob("*.tsx")):
        for command in _IN_JSX.findall(path.read_text(encoding="utf-8")):
            seen += 1
            bad += [f"{path.relative_to(repo)}: {p}" for p in _command_problems(command, root)]
    assert seen > 100, "the scan found too few commands to mean anything"
    assert not bad, "\n".join(bad)
