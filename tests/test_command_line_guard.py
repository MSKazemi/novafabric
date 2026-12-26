"""Guard: a ``nova`` command line that takes a value is built with ``novafabric._command_line``.

The source is read, not run. A failure names the file and the line.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

SRC = Path(__file__).parent.parent / "src" / "novafabric"

FILES = sorted(SRC.rglob("*.py"))
VALUE = "‹value›"
HAND_MADE = re.compile(rf"(?:^|[^\w.\-/])(nova[ \t]+(?:[a-z][^`\n]*?)?{VALUE})")
#: A value that the shell reads before the command, as in ``NAME=value nova ...``.
BEFORE = re.compile(rf"([A-Za-z_]\w*={VALUE}(?:[ \t]+\w+=\S+)*[ \t]+nova [a-z][^`\n]*)")
#: A value that ``quote`` has made one word; it is safe where it stands before the command.
QUOTED = "‹quoted›"
#: A place that ``%`` or ``format`` fills, also when another statement or a logger does it.
PERCENT = re.compile(r"%(?:\(\w+\))?[#0-9.+-]*[sdrifx]")
FIELD = re.compile(r"\{\w*(?:![rsa])?(?::[^{}]*)?\}")
#: The folders whose templates are checked as well as the lines that are put together.
SERVER = ("serve/", "server/")
#: The start of a message, such as "nova seal init: the file ...": not a command.
PREFIX = re.compile(r"(?<![\w.\-/])nova(?: [a-z][a-z-]*)+(?: --[a-z-]+)?:")

#: Not a command line to copy, or safe by its own rule: file and the start of the text.
ALLOWED = {
    # Sentences that name a command or an option; no one can run them as written.
    ("serve/diff_limits.py", "nova serve --max-diff-concurrency, or "),
    ("serve/diff_limits.py", f"nova serve {VALUE}"),
    ("serve/diff_limits.py", "nova serve --max-diff-bytes, or "),
    ("cli/serve.py", "nova serve has used "),
    ("cli/api_proxy.py", "nova api-proxy[/green] listening on "),
    ("metadata_store/cli.py", "nova db upgrade needs "),
    ("runners/_types.py", "nova capture was interrupted ("),
    ("mcp/evidence_server.py", "nova replay mode, whether it is blocked"),
    ("backup/restore.py", "nova pii erase for the subject, "),
    # The name of the command an operation stands for, put together from constants.
    ("serve/console_read.py", f"nova retention {VALUE}"),
    ("serve/console_upload.py", f"nova {VALUE}"),
    # The words of a process to start, not a line to paste.
    ("daemon/client.py", f"nova capture --no-daemon {VALUE}"),
    # The helpers of HELPERS, where they pass a name on.
    ("_command_line.py", "nova_argv with a name that is not written out"),
    ("serve/app.py", "nova_argv with a name that is not written out"),
}
#: Lines still written by hand. They are left out of this check until they move to the
#: helper; do not add to this set.
NOT_YET = {
    ("cli/backup.py", "nova backup verify "),
    ("cli/retention.py", "nova capsule delete "),
}
#: The same for a gap that stands unquoted: instructions to a person restoring a backup.
NOT_YET_GAPS = {("backup/restore.py", "nova pii erase <subject> ")}


def _text(node: ast.AST) -> str:
    """The text of an expression, with ‹value› for what is only known at run time."""
    if isinstance(node, ast.Constant):
        return str(node.value)
    if isinstance(node, ast.JoinedStr):
        return "".join(_text(v) for v in node.values)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _text(node.left) + _text(node.right)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod):
        return PERCENT.sub(VALUE, _text(node.left))
    if isinstance(node, ast.FormattedValue):
        return _text(node.value)
    if isinstance(node, ast.Call) and _name(node) == "quote":
        return QUOTED
    return VALUE


#: What builds a line, and where the name of the command stands in its arguments.
HELPERS = {"nova_command": 0, "nova_argv": 0, "_of_argument": 1, "_one_or_all": 0}


def _name(node: ast.Call) -> str:
    return getattr(node.func, "id", getattr(node.func, "attr", ""))


def hand_made(code: str, *, templates: bool = True) -> list[tuple[int, str]]:
    """``(line, text)`` of each ``nova`` command line that takes a value without the helper.

    With *templates*, a text with a place left to fill counts too, wherever it is filled.
    """
    tree = ast.parse(code)
    found = _in_steps(tree)
    # A docstring is read, not run; the parts of an f-string are read with the whole.
    inside: set[ast.AST] = {n.value for n in ast.walk(tree) if isinstance(n, ast.Expr)
                            and isinstance(n.value, ast.Constant)}
    for node in ast.walk(tree):
        if node in inside:
            continue
        text = ""
        if isinstance(node, ast.Constant) and templates and isinstance(node.value, str):
            text = FIELD.sub(VALUE, PERCENT.sub(VALUE, node.value))
        elif isinstance(node, ast.JoinedStr | ast.BinOp):
            text = _text(node)
            if isinstance(node, ast.JoinedStr):
                inside |= set(node.values)
            else:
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
            elif _name(node) in ("format", "format_map") and isinstance(node.func, ast.Attribute):
                text = re.sub(r"\{[^}]*\}", VALUE, _text(node.func.value))
                inside.add(node.func.value)
            elif _name(node) == "of_field" and "flag" not in {k.arg for k in node.keywords}:
                # It puts the field after the words it is given.
                text = " ".join([*(_text(a) for a in node.args[1:]), VALUE])
        if hit := _hit(text):
            found.append((node.lineno, hit))
    # A template and the statement that fills it are one place.
    return list(dict.fromkeys(found))


#: Text that ends inside a command, so that what is added to it becomes part of the line.
OPEN = re.compile(r"(?:^|[^\w.\-/])nova(?: [^`\n]*)?$")


def _hit(text: str) -> str | None:
    text = PREFIX.sub("", text)
    hit = HAND_MADE.search(text) or BEFORE.search(text)
    return hit[1] if hit else None


def _words(node: ast.AST) -> list[ast.expr] | None:
    """The items of a list or tuple of words, or of the one that a ``join`` takes."""
    if isinstance(node, ast.Call) and _name(node) == "join" and node.args:
        node = node.args[0]
    return node.elts if isinstance(node, ast.List | ast.Tuple) else None


def _joined(node: ast.AST, known: dict[str, str]) -> str:
    """:func:`_text`, with the start of a command for a name or a call that holds one.

    An item of a list or tuple is a word of the same line when it is spread into it, or
    the list is joined. Otherwise it is a value of its own, as in ``return line, note``.
    """
    if isinstance(node, ast.Name):
        return known.get(node.id, VALUE)
    if isinstance(node, ast.Starred | ast.FormattedValue):
        return _joined(node.value, known)
    if isinstance(node, ast.JoinedStr):
        return "".join(_joined(v, known) for v in node.values)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _joined(node.left, known) + _joined(node.right, known)
    if (words := _words(node)) is not None:
        joined = isinstance(node, ast.Call)
        return " ".join(
            _joined(e, known) if joined or isinstance(e, ast.Starred) else _text(e) for e in words
        )
    if isinstance(node, ast.Call) and _name(node) in ("nova_command", "nova_argv") and node.args:
        return _text(node.args[0])
    return _text(node)


def _plain(node: ast.AST) -> str:
    """The text of *node* as it stands, without what the names and calls in it hold."""
    words = _words(node)
    return _text(node) if words is None else " ".join(map(_text, words))


def _added(node: ast.AST) -> tuple[str, ast.expr, str] | None:
    """``(name, what is added, separator)`` of a statement that adds to a name."""
    if isinstance(node, ast.AugAssign) and isinstance(node.op, ast.Add):
        if isinstance(node.target, ast.Name):
            sep = " " if isinstance(node.value, ast.List | ast.Tuple) else ""
            return node.target.id, node.value, sep
    elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.args:
        if node.func.attr in ("append", "extend", "insert"):
            if isinstance(node.func.value, ast.Name):
                return node.func.value.id, node.args[-1], " "
    return None


def _in_steps(tree: ast.AST) -> list[tuple[int, str]]:
    """Each place where a value is added to a command that an earlier statement started.

    The statements are read in the order of the source, whichever branch they are in.
    """
    found: list[tuple[int, str]] = []

    def keep(known: dict[str, str], name: str, text: str) -> None:
        if OPEN.search(PREFIX.sub("", text)):
            known[name] = text
        else:
            known.pop(name, None)

    def visit(node: ast.AST, known: dict[str, str]) -> None:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda):
            own = {a.arg for a in ast.walk(node.args) if isinstance(a, ast.arg)}
            inner = {name: text for name, text in known.items() if name not in own}
            for child in ast.iter_child_nodes(node):
                visit(child, inner)
            return
        if (added := _added(node)) and added[0] in known:
            name, value, sep = added
            before, piece = known[name], _joined(value, known)
            text = before + sep + piece
            # A line that is already reported, here or for the piece alone, is not repeated.
            if (hit := _hit(text)) and not _hit(before) and not _hit(_text(value)):
                found.append((node.lineno, hit))
            keep(known, name, text)
            return
        if isinstance(node, ast.JoinedStr | ast.BinOp) or (
            isinstance(node, ast.expr) and _words(node) is not None
        ):
            text, plain = _joined(node, known), _plain(node)
            if text != plain:
                if (hit := _hit(text)) and not _hit(plain):
                    found.append((node.lineno, hit))
                return
        for child in ast.iter_child_nodes(node):
            visit(child, known)
        if isinstance(node, ast.Assign | ast.AnnAssign) and node.value is not None:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name):
                    keep(known, target.id, _joined(node.value, known))

    visit(tree, {})
    return found


#: A gap that is not quoted, and more of the command after it.
LOOSE_GAP = re.compile(
    r"(?:^|[^\w.\-/])(nova [a-z][^`\n]*?(?<!')<[^<>`\n]+>(?!'|[`\n]|\s+#|[.,;)]*\s*$)[^`\n]*)"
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
    # A closing tag of the console's markup ends a command, as a backtick does.
    return [(line, hit[1]) for line, text in texts
            if (hit := LOOSE_GAP.search(re.sub(r"\[/[^\]\n]*\]", "`", text)))]


def test_no_gap_stands_unquoted_before_another_word() -> None:
    offenders = []
    for path in FILES:
        file = path.relative_to(SRC).as_posix()
        for line, text in loose_gaps(path.read_text(encoding="utf-8")):
            if not any(file == known and text.startswith(start) for known, start in NOT_YET_GAPS):
                offenders.append(f"{file}:{line}: {text}")
    assert offenders == []
    assert loose_gaps('x = 1\ny = "nova diff <a> b"') == [(2, "nova diff <a> b")]
    assert loose_gaps('x = f"run `nova diff <a> {b}`"') == [(1, "nova diff <a> ‹value›")]
    assert loose_gaps('x = "nova seal sign <dir>/m.yaml"') == [(1, "nova seal sign <dir>/m.yaml")]
    assert loose_gaps("""x = "nova diff '<a>' <b>", "run `nova verify <b>` first" """) == []
    assert loose_gaps('x = "nova verify <dir>   # says who signed it"') == []
    assert loose_gaps('x = "[bold]nova pii erase <id>[/bold] for one subject"') == []
    later = loose_gaps('x = "[red]no[/red] run nova redact <dir> --force-unseal"')
    assert later == [(1, "nova redact <dir> --force-unseal")]


def _offenders(src: Path) -> tuple[list[str], set[tuple[str, str]]]:
    """``file:line: text`` of each line under *src* written by hand, and the exceptions used."""
    used, offenders = set(), []
    known = ALLOWED | NOT_YET
    for path in sorted(src.rglob("*.py")):
        file = path.relative_to(src).as_posix()
        code = path.read_text(encoding="utf-8")
        for line, text in hand_made(code, templates=file.startswith(SERVER)):
            allowed = [a for a in known if a[0] == file and text.startswith(a[1])]
            used.update(allowed)
            if not allowed:
                offenders.append(f"{file}:{line}: {text}")
    return offenders, used


def test_every_line_is_built_with_the_helper() -> None:
    offenders, used = _offenders(SRC)
    assert offenders == []
    assert len(FILES) > 500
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
        'f"nova seal init: {problem}; run `nova verify {cdir}`"',
        'f"run nova verify {cdir}: the reasons are listed"',
        # Built in more than one step.
        'cmd = "nova redact"\ncmd += f" {cdir}"',
        'cmd = "nova redact "\ncmd += cdir',
        'cmd = "nova redact"\ncmd = cmd + " " + cdir',
        'cmd = "nova redact"\nprint(f"run `{cmd} {cdir}` first")',
        'cmd: str = "nova redact"\nif force:\n    cmd += " --force"\ncmd += f" {cdir}"\ncmd += x',
        'cmd = "run `nova redact"\ncmd += f" {cdir}`"',
        'cmd = nova_command("nova redact", cdir)\ncmd += f" --output {out}"',
        'line = f"{nova_command("nova redact", cdir)} {extra}"',
        'argv = ["nova", "rollback"]\nargv.append(name)',
        'argv = ["nova"]\nargv += ["rollback", name]',
        'argv = ["nova", "rollback"]\nargv.extend(names)',
        'argv = ["nova", "redact"]\nline = " ".join([*argv, cdir])',
        'cmd = "nova redact"\nline = " ".join([cmd, cdir])',
        'CMD = "nova redact"\ndef f(cdir):\n    return f"{CMD} {cdir}"',
        # Filled later, by a logger or by another statement.
        'logger.warning("to try again, run `nova kg ingest %s`", cdir)',
        'TEMPLATE = "nova redact {cdir}"',
        '"nova redact %(cdir)s" % values',
        '"nova redact {cdir}".format_map(values)',
        # A value that the shell reads before the command.
        'f"NOVAFABRIC_HOME={home} nova serve"',
        '"NOVAFABRIC_HOME=%s nova serve" % home',
    ],
)
def test_a_line_written_by_hand_is_found(code: str) -> None:
    assert len(hand_made(code)) == 1


def test_a_line_written_by_hand_is_reported_at_its_own_line() -> None:
    code = 'import x\n\nanswer = {\n    "cli_equivalent": f"nova redact {cdir}",\n}'
    assert hand_made(code) == [(4, "nova redact ‹value›")]
    steps = 'cmd = "nova redact"\nif x:\n    cmd += f" {cdir}"'
    assert hand_made(steps) == [(3, "nova redact ‹value›")]


def test_a_planted_line_fails_the_guard_with_its_file_and_line(tmp_path: Path) -> None:
    for folder in SERVER:
        (tmp_path / folder).mkdir()
        planted = tmp_path / folder / "planted.py"
        planted.write_text('import x\n\ncli = f"nova redact {x}"\n', encoding="utf-8")
    assert _offenders(tmp_path)[0] == [
        "serve/planted.py:3: nova redact ‹value›",
        "server/planted.py:3: nova redact ‹value›",
    ]


@pytest.mark.parametrize(
    "code",
    [
        '"nova redact <capsule_dir>"',
        '["nova", "kg", "init"]',
        'f"check that `nova serve` runs, then {step}"',
        'nova_command("nova redact", cdir, options=[("--mode", mode)])',
        'f"run `{nova_command("nova redact", cdir)}`"',
        'of_field("node_id", "nova", "seal", "ratchet", "init", flag="--node-id")',
        'f"[red]nova seal init:[/red] {problem}"',
        'f"nova assure: {name} cannot be used"',
        'f"[red]nova init --force:[/red] {problem}"',
        'cmd = "nova redact"\ncmd += " --force"',
        'cmd = "nova redact"\ncmd = other\ncmd += x',
        'note = "run `nova serve` first"\nnote += f" ({reason})"',
        'note = "nova seal init: "\nnote += problem',
        'def f():\n    cmd = "nova redact"\ndef g(cmd):\n    cmd += x',
        'argv = ["nova", "kg", "init"]\nother.append(name)',
        'cmd = nova_command("nova redact", cdir)\nsay(f"run `{cmd}` for {name}")',
        'cmd = nova_command("nova redact", cdir)\npair = (cmd, note)',
        'def f():\n    return nova_command("nova diff", *refs), note',
        'f"NOVA_CAPTURE_LEVEL={quote(level)} nova serve"',
        'logger.warning("nova serve: capsule %r: %s", name, exc)',
        'def f():\n    """Runs nova redact {cdir}."""',
        # A sentence about a setting, not a command that the value stands before.
        '"X=%s: content is stored; unset X and restart nova serve." % level',
    ],
)
def test_other_text_is_not_claimed(code: str) -> None:
    assert hand_made(code) == []
