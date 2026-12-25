"""The ``nova`` command lines the server writes for a person to copy.

Every value in one is quoted, and one that starts with ``-`` stays a value: a run id, an
asset name or a subject can come from an untrusted capsule or client.
"""

from __future__ import annotations

import ast
import functools
import re
import shlex
import shutil
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import typer

from novafabric._command_line import (
    changed_words,
    gap,
    join_words,
    nova_argv,
    nova_command,
    or_gap,
    quote,
)
from novafabric.cli.main import app
from novafabric.serve.shown_paths import shown_record

SRC = Path(__file__).parent.parent / "src" / "novafabric"
HOSTILE = ["$(id)", "`id`", "a'b", 'a"b', "a; id", "~", "~/x", "=ls", "", " ", "é", "a!b"]
#: What a terminal acts on before the shell sees a quote: an end of line, Ctrl-U, the end of
#: a bracketed paste, a control character of two bytes, a change of the writing direction.
UNSEEN = [
    "a\nrm -rf x", "x\x15id\r", "\x1b[201~\x15id\n", "\x9b201~", "\u202eab", "a\tb", "\x7f",
    "it's\n\\n!x\x077", "\u2028",
]


# --------------------------------------------------------------------------- the helper


@pytest.mark.parametrize("value", [*HOSTILE, "-r", "--force", "--", "-"])
def test_a_shell_reads_every_value_back_as_one_word(value: str) -> None:
    line = nova_command("nova x", value, "last", options=[("--name", value), "--json"])
    argv = subprocess.run(
        ["sh", "-c", f'nova() {{ printf "%s\\0" "$@"; }}; {line}'],
        capture_output=True, text=True, check=True, env={"HOME": "/h", "PATH": "/usr/bin:/bin"},
    ).stdout.split("\0")[:-1]
    if value.startswith("-") and value != "-":
        assert argv == ["x", "--name", value, "--json", "--", value, "last"]
    else:
        assert argv == ["x", value, "last", "--name", value, "--json"]


@pytest.mark.parametrize("value", UNSEEN)
@pytest.mark.parametrize("shell", ["bash", "zsh"])
def test_a_control_character_is_written_as_an_escape(shell: str, value: str) -> None:
    line = nova_command("nova x", value, Path("~") / value, options=[("--name", value)])
    assert line.isprintable()
    if not (found := shutil.which(shell)):
        pytest.skip(f"no {shell} here")
    argv = subprocess.run(
        [found, "-c", f'nova() {{ printf "%s\\0" "$@"; }}; {line}'], capture_output=True,
        check=True, env={"HOME": "/h", "PATH": "/usr/bin:/bin", "LC_ALL": "C.UTF-8"},
    ).stdout.decode().split("\0")[:-1]
    assert argv == ["x", value, f"/h/{value}", "--name", value]


def test_a_nul_which_no_argument_can_hold_does_not_end_the_word() -> None:
    assert quote("a\0b") == r"$'a\\0b'"


def test_a_gap_before_another_word_is_no_redirection(tmp_path: Path) -> None:
    (tmp_path / "victim.txt").write_text("kept")
    (tmp_path / "path").write_text("")
    for line in (
        nova_command("nova diff", gap("path"), "victim.txt"),
        nova_command("nova seal sign", gap("path", "victim.txt")),
        nova_command("nova x", "-a", options=[("--output", gap("path"))]),
    ):
        subprocess.run(["bash", "-c", f"nova() {{ :; }}; {line}"], cwd=tmp_path, check=True)
        assert (tmp_path / "victim.txt").read_text() == "kept", line
        assert sorted(p.name for p in tmp_path.iterdir()) == ["path", "victim.txt"], line


def test_a_plain_line_is_written_as_before() -> None:
    line = nova_command("nova replay", Path("/c/r1"), options=[("--mode", "exact"), None])
    assert line == "nova replay /c/r1 --mode exact"
    first = nova_command("nova verify", gap("capsule_dir"), options=["--json"], options_first=True)
    assert first == "nova verify --json <capsule_dir>"


def test_a_leading_equals_sign_is_quoted_because_zsh_expands_it() -> None:
    assert quote("=ls") == "'=ls'"


def test_the_home_of_a_path_stays_open_to_the_shell_and_that_of_a_text_does_not() -> None:
    assert nova_command("nova redact", Path("~/my runs/r1")) == "nova redact ~/'my runs/r1'"
    assert nova_command("nova redact", Path("~/runs/r1")) == "nova redact ~/runs/r1"
    assert nova_command("nova redact", "~/runs/r1") == "nova redact '~/runs/r1'"


def test_a_missing_value_is_a_visible_gap_that_holds_no_shell_syntax() -> None:
    assert nova_command("nova redact", or_gap("  ", "capsule_dir")) == "nova redact <capsule_dir>"
    assert nova_command("nova redact", or_gap(None, "capsule_dir")) == "nova redact <capsule_dir>"
    assert nova_command("nova redact", or_gap("r1", "capsule_dir")) == "nova redact r1"
    assert nova_command("nova register", gap("$(id)>x\n.yaml")) == "nova register <__id__x_.yaml>"
    line = nova_command("nova seal sign", gap("dir>x", "/capsule.yaml"))
    assert line == "nova seal sign '<dir_x>/capsule.yaml'"
    last = nova_command("nova diff", gap("path of r1"), gap("path of r2"))
    assert last == "nova diff '<path of r1>' <path of r2>"
    assert nova_command("nova redact", "<capsule_dir>") == "nova redact '<capsule_dir>'"


def test_the_words_can_be_changed_before_they_are_quoted() -> None:
    words = nova_argv("nova kg ingest", "-x", options=[("--path", "a'b")])
    assert words == ["nova", "kg", "ingest", "--path", "a'b", "--", "-x"]
    assert shlex.split(join_words(words)) == words
    line = nova_command(
        "nova register", gap("a'b.yaml"), Path("~/a'b"), options=[("--note", "x a'b")]
    )
    # In the line itself the value is in pieces; its words still hold it whole.
    assert "a'b" not in line
    changed = changed_words(line.words, lambda word: word.replace("a'b", "[cut it]"))
    assert join_words(changed) == "nova register '<_cut it_.yaml>' ~/'[cut it]' --note 'x [cut it]'"


def test_a_record_shown_without_server_paths_is_still_a_safe_line(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HOME", "/home/u v")

    def shown(line: str) -> str:
        return str(shown_record({"cli_equivalent": line}, full=False)["cli_equivalent"])

    # The shell expands a "~/" only outside quotes.
    assert shown(nova_command("nova redact", Path("/home/u v/r1"))) == "nova redact ~/'r1'"
    assert shown(nova_command("nova redact", Path("/home/u v/r\n1"))) == r"nova redact ~/$'r\n1'"
    assert shown(nova_command("nova redact", "a '/home/u v/r1")).endswith("~/r1'")
    # A name that is left alone must not become an option.
    line = nova_command("nova replay", Path("/srv/runs/--allow-mutating"), options=["--dry-run"])
    assert shown(line) == "nova replay ./--allow-mutating --dry-run"
    assert shown("nova replay /srv/runs/01X --output=/srv/b.zip") == (
        "nova replay 01X --output=b.zip"
    )
    # zsh reads a word such as =ls as the path of that command.
    assert shown(nova_command("nova redact", "/srv/=ls")) == "nova redact ./=ls"


@pytest.mark.parametrize("value", ["/..", "/.", "/srv/..", "/../..", "/.. -t", "/srv/../"])
def test_a_shown_line_keeps_an_argument_that_is_the_root(value: str) -> None:
    line = nova_command("nova redact", value, options=[("--output", value), "--dry-run"])
    shown = shown_record({"cli_equivalent": line}, full=False)["cli_equivalent"]
    kept = value.replace(value.split()[0], "/")
    assert shlex.split(shown) == ["nova", "redact", kept, "--output", kept, "--dry-run"]


# --------------------------------------------------------------------- the source code

FILES = sorted([*(SRC / "serve").rglob("*.py"), *(SRC / "server").rglob("*.py"),
                SRC / "cli" / "serve.py"])
VALUE = "‹value›"
HAND_MADE = re.compile(rf"(?:^|[^\w.\-/])(nova (?:[a-z][^`\n]*?)?{VALUE})")

#: Not a command line to copy, or safe by its own rule: file and the start of the text.
ALLOWED = {
    # Sentences that name an option of `nova serve`, both from constants.
    ("serve/diff_limits.py", "nova serve --max-diff-concurrency, or "),
    ("serve/diff_limits.py", f"nova serve {VALUE}"),
    ("serve/diff_limits.py", "nova serve --max-diff-bytes, or "),
    ("cli/serve.py", "nova serve has used "),
    # The two helpers of HELPERS that are defined there.
    ("serve/app.py", "nova_argv with a name that is not written out"),
}


def _text(node: ast.AST) -> str:
    """The text of an expression, with ‹value› for what is only known at run time."""
    if isinstance(node, ast.Constant):
        return str(node.value)
    if isinstance(node, ast.JoinedStr):
        return "".join(_text(v) for v in node.values)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _text(node.left) + _text(node.right)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod):
        return re.sub(r"%[sdr]", VALUE, _text(node.left))
    return VALUE


#: What builds a line, and where the name of the command stands in its arguments.
HELPERS = {"nova_command": 0, "nova_argv": 0, "_of_argument": 1, "_one_or_all": 0}


def _name(node: ast.Call) -> str:
    return getattr(node.func, "id", getattr(node.func, "attr", ""))


def hand_made(code: str) -> list[tuple[int, str]]:
    """``(line, text)`` of each ``nova`` command line that takes a value without the helper."""
    found: list[tuple[int, str]] = []
    inside: set[ast.AST] = set()
    for node in ast.walk(ast.parse(code)):
        if node in inside:
            continue
        text = ""
        if isinstance(node, ast.JoinedStr | ast.BinOp):
            text = _text(node)
            if isinstance(node, ast.BinOp):
                inside |= {n for n in ast.walk(node) if isinstance(n, ast.BinOp | ast.JoinedStr)}
        elif isinstance(node, ast.List | ast.Tuple):
            text = " ".join(_text(e) for e in node.elts)
        elif isinstance(node, ast.Call):
            if _name(node) in HELPERS:
                command = [*node.args, None, None][HELPERS[_name(node)]]
                if not (
                    isinstance(command, ast.Constant) and str(command.value).startswith("nova ")
                ):
                    found.append((node.lineno, f"{_name(node)} with a name that is not written out"))
            elif _name(node) == "format" and isinstance(node.func, ast.Attribute):
                text = re.sub(r"\{[^}]*\}", VALUE, _text(node.func.value))
            elif _name(node) == "of_field" and "flag" not in {k.arg for k in node.keywords}:
                # It puts the field after the words it is given.
                text = " ".join([*(_text(a) for a in node.args[1:]), VALUE])
        if hit := HAND_MADE.search(text):
            found.append((node.lineno, hit[1]))
    return found


#: A gap that is not quoted, and more of the command after it.
LOOSE_GAP = re.compile(
    r"(?:^|[^\w.\-/])(nova [a-z][^`\n]*?(?<!')<[^<>`\n]+>(?!'|[`\n]|[.,;)]*\s*$)[^`\n]*)"
)


def loose_gaps(code: str) -> list[tuple[int, str]]:
    """``(line, text)`` of each place where a shell takes the end of a gap for a redirection."""
    tree = ast.parse(code)
    prose = {
        node.value for node in ast.walk(tree)
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
    }
    texts = [(n.lineno, _text(n)) for n in ast.walk(tree)
             if isinstance(n, ast.Constant | ast.JoinedStr | ast.BinOp) and n not in prose]
    return [(line, hit[1]) for line, text in texts if (hit := LOOSE_GAP.search(text))]


def test_no_gap_stands_unquoted_before_another_word() -> None:
    assert [f"{path.relative_to(SRC)}:{line}: {text}" for path in FILES
            for line, text in loose_gaps(path.read_text(encoding="utf-8"))] == []
    assert loose_gaps('x = 1\ny = "nova diff <a> b"') == [(2, "nova diff <a> b")]
    assert loose_gaps('x = f"run `nova diff <a> {b}`"') == [(1, "nova diff <a> ‹value›")]
    assert loose_gaps('x = "nova seal sign <dir>/m.yaml"') == [(1, "nova seal sign <dir>/m.yaml")]
    assert loose_gaps("""x = "nova diff '<a>' <b>", "run `nova verify <b>` first" """) == []


def test_the_server_builds_every_line_with_the_helper() -> None:
    used, offenders = set(), []
    for path in FILES:
        file = path.relative_to(SRC).as_posix()
        for line, text in hand_made(path.read_text(encoding="utf-8")):
            allowed = [a for a in ALLOWED if a[0] == file and text.startswith(a[1])]
            used.update(allowed)
            if not allowed:
                offenders.append(f"{file}:{line}: {text}")
    assert offenders == []
    assert len(FILES) > 50
    assert ALLOWED - used == set(), "no longer needed in ALLOWED"


@pytest.mark.parametrize(
    "code",
    [
        'f"nova redact {cdir}"',
        'f"run `nova verify {cdir}` first"',
        'f"nova {sub}"',
        '"nova redact " + cdir',
        '"nova unregister " + name + "@" + version',
        'f"nova unregister {ref}" + (" --force" if force else "")',
        '"nova redact %s" % cdir',
        '"nova redact {}".format(cdir)',
        '["nova", "rollback", name]',
        '["nova", "rollback", *names]',
        'of_field("run_id", "nova", "export-aibom")',
        "nova_command(name, cdir)",
    ],
)
def test_a_line_written_by_hand_is_found(code: str) -> None:
    assert len(hand_made(code)) == 1


def test_a_line_written_by_hand_is_reported_at_its_own_line() -> None:
    code = 'import x\n\nanswer = {\n    "cli_equivalent": f"nova redact {cdir}",\n}'
    assert hand_made(code) == [(4, "nova redact ‹value›")]


@pytest.mark.parametrize(
    "code",
    [
        '"nova redact <capsule_dir>"',
        '["nova", "kg", "init"]',
        'f"check that `nova serve` runs, then {step}"',
        'nova_command("nova redact", cdir, options=[("--mode", mode)])',
        'f"run `{nova_command("nova redact", cdir)}`"',
        'of_field("node_id", "nova", "seal", "ratchet", "init", flag="--node-id")',
    ],
)
def test_other_text_is_not_claimed(code: str) -> None:
    assert hand_made(code) == []


# ----------------------------------------------------- the commands and options exist


def _options(node: ast.AST) -> Iterator[tuple[str, bool]]:
    """``(flag, takes a value)`` for each option written out in *node*."""
    if isinstance(node, ast.IfExp):
        yield from _options(node.body)
        yield from _options(node.orelse)
    elif isinstance(node, ast.Tuple):
        yield str(ast.literal_eval(node.elts[0])), True
    elif isinstance(node, ast.Constant) and node.value is not None:
        yield str(node.value), False
    elif isinstance(node, ast.List):
        for item in node.elts:
            yield from _options(item)


def _lines(tree: ast.AST) -> Iterator[tuple[str, int | None, list[tuple[str, bool]]]]:
    """``(command, number of arguments, options)`` of each line the source writes out."""
    for node in ast.walk(tree):
        kind = _name(node) if isinstance(node, ast.Call) else ""
        if kind in ("_of_argument", "_one_or_all"):
            name = ast.literal_eval(node.args[HELPERS[kind]])
            yield name, 1, []
            if kind == "_one_or_all":
                yield name, 0, [("--all", False)]
        elif kind in HELPERS and isinstance(node.args[0], ast.Constant):
            starred = any(isinstance(a, ast.Starred) for a in node.args)
            given = [o for k in node.keywords if k.arg == "options" for o in _options(k.value)]
            yield ast.literal_eval(node.args[0]), None if starred else len(node.args) - 1, given
        values = []
        if isinstance(node, ast.Call):
            values = [k.value for k in node.keywords if k.arg == "cli_equivalent"]
            values += [a for a in node.args if _name(node) in ("_spec", "of_command")]
        elif isinstance(node, ast.Dict):
            values = [v for k, v in zip(node.keys, node.values, strict=True)
                      if isinstance(k, ast.Constant) and k.value == "cli_equivalent"]
        for value in values:
            text = value.value if isinstance(value, ast.Constant) else None
            if isinstance(text, str) and text.startswith("nova "):
                words = re.sub(r"'?<[^>]*>'?", "GAP", text).split()
                plain = [w for w in words if w.islower() or w == "nova"]
                name = " ".join(w for w in plain if not w.startswith("-"))
                rest = words[len(name.split()):]
                flags = [(w, rest[i + 1: i + 2] == ["GAP"] and not _is_flag(name, w))
                         for i, w in enumerate(rest) if w.startswith("--")]
                yield name, rest.count("GAP") - sum(v for _, v in flags), flags


@functools.cache
def _nova() -> typer.main.TyperGroup:
    return typer.main.get_command(app)


def _command(name: str) -> Any:
    command = _nova()
    for word in name.split()[1:]:
        command = getattr(command, "commands", {}).get(word)
    return command


def _is_flag(name: str, option: str) -> bool:
    """Whether *option* of the command takes no value."""
    params = getattr(_command(name), "params", ())
    return any(option in p.opts and getattr(p, "is_flag", False) for p in params)


def _problem(name: str, arguments: int | None, options: list[tuple[str, bool]]) -> str | None:
    command = _command(name)
    if command is None:
        return "no such command"
    if getattr(command, "commands", None):
        return "a group, not a command"
    known = {o: p for p in command.params if p.param_type_name == "option" for o in p.opts}
    for flag, takes_value in options:
        if flag not in known:
            return f"no option {flag}"
        if bool(getattr(known[flag], "is_flag", False)) is takes_value:
            return f"{flag} takes {'no ' if takes_value else 'a '}value"
    given = {id(known[flag]) for flag, _ in options}
    if missing := [o for o, p in known.items() if p.required and id(p) not in given]:
        return f"needs {', '.join(missing)}"
    places = [p for p in command.params if p.param_type_name == "argument"]
    if arguments is not None:
        fewest = sum(p.required for p in places)
        most = None if any(p.nargs == -1 for p in places) else len(places)
        if arguments < fewest or (most is not None and arguments > most):
            return f"takes {fewest} to {most} arguments, not {arguments}"
    return None


def test_every_line_names_a_command_that_takes_what_it_is_given() -> None:
    checked, wrong = 0, []
    for path in FILES:
        for line in _lines(ast.parse(path.read_text(encoding="utf-8"))):
            checked += 1
            if problem := _problem(*line):
                wrong.append(f"{path.relative_to(SRC)}: {line[0]}: {problem}")
    assert wrong == []
    assert checked > 60


def test_the_check_sees_a_wrong_line() -> None:
    assert _problem("nova eval", 1, []) == "a group, not a command"
    assert _problem("nova approve", 1, [("--role", True)]) == "no option --role"
    assert _problem("nova export-evidence", 1, []) == "needs --output, -o"
    assert _problem("nova replay", 1, [("--dry-run", True)]) == "--dry-run takes no value"
    assert _problem("nova redact", 2, []) == "takes 1 to 1 arguments, not 2"
