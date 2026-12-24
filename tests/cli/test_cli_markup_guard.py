"""Guard: dynamic values inside Rich markup strings in the CLI go through ``safe()``.

``console.print(f"[red]Error:[/red] {exc}")`` parses ``exc`` as markup: a value
containing ``[/x]`` raises ``rich.errors.MarkupError`` (a traceback instead of the
message), and ``[conceal]`` / ``[link=...]`` change what the reader sees. The rule
and the helper live in ``src/novafabric/cli/_markup.py``.

The checker is an AST scan, not a regex. It looks at every call ``<recv>.print(...)``,
``<recv>.log(...)`` or ``<recv>.rule(...)`` under ``src/novafabric/cli/`` where
``<recv>`` is console-like:

* a name or attribute whose last component contains ``console`` (``console``,
  ``err_console``, ``self._console``);
* a direct ``Console(...)`` call (``Console(stderr=True).print(...)``);
* a module-level-or-local name assigned from one of the above
  (``err = Console(stderr=True)``, ``printer = err_console if v else console``).

When the call does not pass ``markup=False`` and its first positional argument is an
f-string, every top-level replacement field of that f-string is an offender unless:

* its value is wrapped: ``safe(...)``, ``escape(...)``, ``markup.escape(...)``, or a
  helper of the same module that can only return such a call (``_escaping_helpers``);
* it cannot carry markup: a constant, ``len()``/``int()``/``float()``/``round()``/
  ``abs()``/``bool()``/``hex()``/``oct()``/``bin()``, a comparison, a unary
  operator, a conditional whose branches are both constants, or a field with a
  numeric format spec (``{n:,}``, ``{x:.2f}``, ``{p:.0%}``).

An ``int`` interpolated as ``{n}`` is still counted: the scan has no type
information, and wrapping it costs nothing.

Known gaps (by design, to keep the checker small): markup assembled with ``+`` or
``.format()``, a pre-built f-string held in a variable, and ``rich.print``.

**Ratchet.** Call sites that predate the guard are listed in
``cli_markup_baseline.txt`` as ``path:function:count``. Enforcement is **per file**:
the test fails when a file's total goes up or a file outside the baseline gains an
offender; it warns when a file's total goes down so the baseline can be lowered by
hand in the same change. The function column says where to look; it is not enforced,
so renaming or moving a function does not trip the guard.

**Caught exceptions have no baseline.** An error message is where the loss hurts most:
``pip install 'novafabric[serve]'`` printed as ``pip install 'novafabric'``. So a name
bound by ``except ... as exc``, or assigned from it inside that handler, may reach a
markup-parsed console call only through ``safe()`` or a helper of the same module whose
every return is an escape call. That holds for each positional argument, f-string or not.

Regenerate the baseline (only to lower it, or to calibrate it)::

    .venv/bin/python tests/cli/test_cli_markup_guard.py > tests/cli/cli_markup_baseline.txt
"""

from __future__ import annotations

import ast
import sys
import warnings
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
CLI_ROOT = REPO_ROOT / "src" / "novafabric" / "cli"
BASELINE_PATH = Path(__file__).with_name("cli_markup_baseline.txt")

_CONSOLE_METHODS = frozenset({"print", "log", "rule"})
_ESCAPE_FUNCTIONS = frozenset({"safe", "escape"})
_NUMERIC_BUILTINS = frozenset({"len", "int", "float", "round", "abs", "bool", "hex", "oct", "bin"})
_NUMERIC_SPEC_TYPES = frozenset("bcdeEfFgGnoxX%")
_MODULE = "<module>"

_BASELINE_HEADER = """\
# Rich-markup call sites in src/novafabric/cli/ that predate the markup guard.
# Format: path:function:count (count = unescaped f-string fields in that function).
# Enforced per FILE by tests/cli/test_cli_markup_guard.py: a file's total may only
# go down. Fix a call site with novafabric.cli._markup.safe(), then lower its line.
# Regenerate: .venv/bin/python tests/cli/test_cli_markup_guard.py > tests/cli/cli_markup_baseline.txt
"""


@dataclass(frozen=True)
class Offender:
    """One unescaped replacement field in a markup-parsed console call."""

    path: str
    function: str
    line: int
    expr: str


# --------------------------------------------------------------------------- checker


def _terminal_name(node: ast.expr) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _is_console_expr(node: ast.expr, aliases: set[str]) -> bool:
    if isinstance(node, ast.Call):
        return _terminal_name(node.func) == "Console"
    if isinstance(node, ast.IfExp):
        return _is_console_expr(node.body, aliases) and _is_console_expr(node.orelse, aliases)
    name = _terminal_name(node)
    if name is None:
        return False
    if "console" in name.lower():
        return True
    return isinstance(node, ast.Name) and name in aliases


def _console_aliases(tree: ast.AST) -> set[str]:
    """Names assigned (anywhere in the module) from a console-like expression."""
    assigns = [
        (node.targets[0].id, node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign)
        and len(node.targets) == 1
        and isinstance(node.targets[0], ast.Name)
    ]
    aliases: set[str] = set()
    changed = True
    while changed:  # bounded: each pass adds at least one name or stops
        changed = False
        for name, value in assigns:
            if name not in aliases and _is_console_expr(value, aliases):
                aliases.add(name)
                changed = True
    return aliases


def _markup_disabled(call: ast.Call) -> bool:
    return any(
        kw.arg == "markup" and isinstance(kw.value, ast.Constant) and kw.value.value is False
        for kw in call.keywords
    )


def _is_escape_call(node: ast.expr) -> bool:
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    if isinstance(func, ast.Name):
        return func.id in _ESCAPE_FUNCTIONS
    if isinstance(func, ast.Attribute) and func.attr == "escape":
        return _terminal_name(func.value) == "markup"
    return False


def _is_constant_branch(node: ast.expr) -> bool:
    if isinstance(node, ast.Constant):
        return True
    return (
        isinstance(node, ast.IfExp)
        and _is_constant_branch(node.body)
        and _is_constant_branch(node.orelse)
    )


def _is_safe_value(node: ast.expr) -> bool:
    if _is_escape_call(node):
        return True
    if isinstance(node, (ast.Constant, ast.Compare, ast.UnaryOp)):
        return True
    if isinstance(node, ast.IfExp):
        return _is_constant_branch(node)
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in _NUMERIC_BUILTINS
    )


def _has_numeric_spec(field: ast.FormattedValue) -> bool:
    spec = field.format_spec
    if not isinstance(spec, ast.JoinedStr):
        return False
    parts: list[str] = []
    for part in spec.values:
        if not (isinstance(part, ast.Constant) and isinstance(part.value, str)):
            return False  # a nested {field} in the spec: not provably numeric
        parts.append(part.value)
    text = "".join(parts)
    return bool(text) and (text[-1] in _NUMERIC_SPEC_TYPES or "," in text or "_" in text)


def _is_safe_field(field: ast.FormattedValue, helpers: set[str]) -> bool:
    value = field.value
    if isinstance(value, ast.Call) and isinstance(value.func, ast.Name):
        if value.func.id in helpers:
            return True
    return _has_numeric_spec(field) or _is_safe_value(value)


class _Scanner(ast.NodeVisitor):
    def __init__(self, path: str, tree: ast.Module) -> None:
        self.path = path
        self.aliases = _console_aliases(tree)
        self.helpers = _escaping_helpers(tree)
        self.stack: list[str] = []
        self.offenders: list[Offender] = []

    def _visit_function(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        # Decorators, defaults and annotations belong to the enclosing scope.
        for decorator in node.decorator_list:
            self.visit(decorator)
        self.visit(node.args)
        if node.returns is not None:
            self.visit(node.returns)
        self.stack.append(node.name)
        for stmt in node.body:
            self.visit(stmt)
        self.stack.pop()

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._visit_function(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._visit_function(node)

    def visit_Call(self, node: ast.Call) -> None:
        func = node.func
        if (
            isinstance(func, ast.Attribute)
            and func.attr in _CONSOLE_METHODS
            and _is_console_expr(func.value, self.aliases)
            and not _markup_disabled(node)
            and node.args
            and isinstance(node.args[0], ast.JoinedStr)
        ):
            function = self.stack[-1] if self.stack else _MODULE
            for part in node.args[0].values:
                if isinstance(part, ast.FormattedValue) and not _is_safe_field(
                    part, self.helpers
                ):
                    self.offenders.append(
                        Offender(
                            path=self.path,
                            function=function,
                            line=getattr(part.value, "lineno", node.lineno),
                            expr=ast.unparse(part.value),
                        )
                    )
        self.generic_visit(node)


def find_offenders(source: str, path: str = "<string>") -> list[Offender]:
    """Unescaped f-string fields in markup-parsed console calls in *source*."""
    tree = ast.parse(source, filename=path)
    scanner = _Scanner(path, tree)
    scanner.visit(tree)
    return scanner.offenders


def _escaping_helpers(tree: ast.Module) -> set[str]:
    """Module functions whose every ``return`` is an escape call.

    Not one with a decorator, or whose name is bound a second time anywhere in the module
    (another function, a parameter, a variable, an import): a call may then not reach it.
    """
    bound = Counter(
        name
        for node in ast.walk(tree)
        for name in (
            [node.name] if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            else [node.arg] if isinstance(node, ast.arg)
            else [node.id] if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load)
            else [node.asname or node.name] if isinstance(node, ast.alias)
            else [node.name] if isinstance(node, ast.ExceptHandler) and node.name
            else []
        )
    )
    helpers: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and not node.decorator_list and bound[node.name] == 1:
            returns = [n.value for n in ast.walk(node) if isinstance(n, ast.Return)]
            if returns and all(v is not None and _is_escape_call(v) for v in returns):
                helpers.add(node.name)
    return helpers


class _ErrorScanner(ast.NodeVisitor):
    """Caught exceptions printed as Rich markup without an escape."""

    def __init__(self, path: str, tree: ast.Module) -> None:
        self.path = path
        self.aliases = _console_aliases(tree)
        self.helpers = _escaping_helpers(tree)
        self.caught: frozenset[str] = frozenset()
        self.function = _MODULE
        self.offenders: list[Offender] = []

    def _leaks(self, node: ast.AST) -> bool:
        if isinstance(node, ast.Name):
            return node.id in self.caught
        if isinstance(node, ast.expr) and _is_escape_call(node):
            return False
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id in self.helpers | {"type", "isinstance"}:
                return False
        return any(self._leaks(child) for child in ast.iter_child_nodes(node))

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        outer, self.function = self.function, node.name
        self.generic_visit(node)
        self.function = outer

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
        outer = self.caught
        if node.name:
            self.caught = outer | {node.name}
        self.generic_visit(node)
        self.caught = outer

    def visit_Assign(self, node: ast.Assign) -> None:
        self.generic_visit(node)
        if self._leaks(node.value):
            names = {t.id for t in node.targets if isinstance(t, ast.Name)}
            self.caught = self.caught | names

    def visit_Call(self, node: ast.Call) -> None:
        func = node.func
        if (
            isinstance(func, ast.Attribute)
            and func.attr in _CONSOLE_METHODS
            and _is_console_expr(func.value, self.aliases)
            and not _markup_disabled(node)
        ):
            self.offenders.extend(
                Offender(self.path, self.function, node.lineno, ast.unparse(arg))
                for arg in node.args
                if self._leaks(arg)
            )
        self.generic_visit(node)


def find_unescaped_errors(source: str, path: str = "<string>") -> list[Offender]:
    """Console calls in *source* that print a caught exception as markup."""
    tree = ast.parse(source, filename=path)
    scanner = _ErrorScanner(path, tree)
    scanner.visit(tree)
    return scanner.offenders


def scan_tree(root: Path = CLI_ROOT) -> list[Offender]:
    offenders: list[Offender] = []
    for file in sorted(root.rglob("*.py")):
        rel = file.relative_to(REPO_ROOT).as_posix()
        offenders.extend(find_offenders(file.read_text(encoding="utf-8"), rel))
    return offenders


# --------------------------------------------------------------------------- baseline


class BaselineError(ValueError):
    """A malformed line in the markup baseline file."""


def parse_baseline(text: str) -> dict[tuple[str, str], int]:
    entries: dict[tuple[str, str], int] = {}
    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.rsplit(":", 2)
        if len(parts) != 3 or not parts[0] or not parts[1]:
            raise BaselineError(f"line {number}: expected path:function:count, got {raw!r}")
        path, function, count_text = parts
        if not count_text.isdigit() or int(count_text) < 1:
            raise BaselineError(f"line {number}: count must be a positive integer: {raw!r}")
        key = (path, function)
        if key in entries:
            raise BaselineError(f"line {number}: duplicate entry {path}:{function}")
        entries[key] = int(count_text)
    return entries


def counts_by_function(offenders: list[Offender]) -> dict[tuple[str, str], int]:
    return dict(Counter((o.path, o.function) for o in offenders))


def render_baseline(offenders: list[Offender]) -> str:
    counts = counts_by_function(offenders)
    lines = [f"{path}:{function}:{count}" for (path, function), count in sorted(counts.items())]
    return _BASELINE_HEADER + "\n".join(lines) + ("\n" if lines else "")


def _per_file(counts: dict[tuple[str, str], int]) -> Counter[str]:
    totals: Counter[str] = Counter()
    for (path, _function), count in counts.items():
        totals[path] += count
    return totals


def compare_to_baseline(
    current: dict[tuple[str, str], int], baseline: dict[tuple[str, str], int]
) -> tuple[list[str], list[str]]:
    """Per-file comparison: (regressions, improvements), each a sorted list of messages."""
    now, then = _per_file(current), _per_file(baseline)
    regressions: list[str] = []
    improvements: list[str] = []
    for path in sorted(set(now) | set(then)):
        if now[path] > then[path]:
            where = "not in the baseline" if then[path] == 0 else f"baseline {then[path]}"
            regressions.append(f"{path}: {now[path]} unescaped field(s), {where}")
        elif now[path] < then[path]:
            improvements.append(f"{path}: {now[path]} now, baseline {then[path]} (lower it)")
    return regressions, improvements


# --------------------------------------------------------------------------- unit tests


def _exprs(source: str) -> list[str]:
    return [o.expr for o in find_offenders(source)]


def test_unescaped_value_in_markup_is_flagged() -> None:
    assert _exprs('console.print(f"[red]{exc}[/red]")') == ["exc"]


@pytest.mark.parametrize(
    "wrapped",
    ["safe(exc)", "escape(str(exc))", "markup.escape(str(exc))", "rich.markup.escape(str(exc))"],
)
def test_wrapped_value_is_not_flagged(wrapped: str) -> None:
    assert _exprs(f'console.print(f"[red]{{{wrapped}}}[/red]")') == []


_HELPER = "def shown(value):\n    return escape(visible(value))\n"
_USE = 'console.print(f"[red]{shown(x)}[/red] {shown(y)!r:>9}")\n'


def test_a_helper_that_always_escapes_is_not_flagged() -> None:
    assert _exprs(_HELPER + _USE) == []


@pytest.mark.parametrize(
    "source",
    [
        _USE,  # defined elsewhere: not seen, so not trusted
        "def shown(value):\n    return visible(value)\n" + _USE,
        "def shown(value):\n    if value:\n        return value\n    return escape(value)\n" + _USE,
        "def shown(value):\n    escape(value)\n" + _USE,
        "def shown(value):\n    return escape(value) + value\n" + _USE,
        "@undo\n" + _HELPER + _USE,
        _HELPER + "shown = str\n" + _USE,
        _HELPER + "from x import shown\n" + _USE,
        _HELPER + "def f(shown):\n    " + _USE,
        _HELPER + "class C:\n    def shown(self, value):\n        return value\n" + _USE,
    ],
)
def test_a_helper_that_may_not_escape_is_flagged(source: str) -> None:
    assert _exprs(source) == ["shown(x)", "shown(y)"]


def test_only_the_helpers_own_result_is_trusted() -> None:
    assert _exprs(_HELPER + 'console.print(f"{shown(x) + y} {str(shown(x))}")') == [
        "shown(x) + y", "str(shown(x))",
    ]


def test_the_helpers_of_nova_verify_print_hostile_text_as_written() -> None:
    from rich.console import Console

    from novafabric.cli import verify

    hostile = "[/red] [link=https://example.invalid]x[/link] [conceal]hidden[/conceal] \\"
    for helper in (verify._archive_text, verify._shown):
        console = Console(record=True, width=200, color_system=None)
        console.print(f"[red]{helper(hostile)}[/red]")
        assert hostile in console.export_text()


def test_markup_false_is_not_flagged() -> None:
    assert _exprs('console.print(f"{x}", markup=False)') == []


def test_markup_true_is_still_flagged() -> None:
    assert _exprs('console.print(f"{x}", markup=True)') == ["x"]


def test_plain_strings_are_not_flagged() -> None:
    source = (
        'console.print("[red]static label[/red]")\n'
        'console.print("[dim]no fields[/dim]", style="bold")\n'
        'console.print(f"[green]ok[/green]")\n'
    )
    assert _exprs(source) == []


def test_fields_without_markup_tags_are_still_flagged() -> None:
    # A bare f"{value}" is parsed as markup too: "[/x]" in the value still raises.
    assert _exprs('err_console.print(f"{path}")') == ["path"]


def test_each_unescaped_field_counts_once() -> None:
    source = 'console.print(f"[b]{a}[/b] {b} {safe(c)} {d.attr!r}")'
    assert _exprs(source) == ["a", "b", "d.attr"]


def test_implicit_concatenation_is_one_fstring() -> None:
    source = (
        "console.print(\n"
        '    f"[green]Added[/green] {run_id} "\n'
        '    "to session "\n'
        '    f"{safe(session_id)} as turn {seq}"\n'
        ")\n"
    )
    assert _exprs(source) == ["run_id", "seq"]


@pytest.mark.parametrize(
    "field",
    [
        "{n:,}",
        "{ratio:.2f}",
        "{share:.0%}",
        "{count:d}",
        "{len(items)}",
        "{int(raw)}",
        "{a == b}",
        "{key in seen}",
        "{not ok}",
        "{-delta}",
        "{3}",
        "{'yes' if ok else 'no'}",
        "{'[green]PASS[/green]' if ok else '[red]FAIL[/red]'}",
    ],
)
def test_values_that_cannot_carry_markup_are_not_flagged(field: str) -> None:
    assert _exprs(f'console.print(f"[dim]{field}[/dim]")') == []


@pytest.mark.parametrize(
    "field",
    ["{name:>20}", "{value!s:<8}", "{x or '-'}", "{', '.join(xs)}", "{x if c else y}", "{sum(xs)}"],
)
def test_values_that_can_carry_markup_are_flagged(field: str) -> None:
    assert len(_exprs(f'console.print(f"{field}")')) == 1


def test_nested_spec_field_is_not_numeric() -> None:
    assert len(_exprs('console.print(f"{value:{width}}")')) == 1


@pytest.mark.parametrize(
    "receiver",
    [
        "console",
        "err_console",
        "_console",
        "self.console",
        "self._err_console",
        "Console(stderr=True)",
    ],
)
def test_console_like_receivers(receiver: str) -> None:
    for method in ("print", "log", "rule"):
        assert _exprs(f'{receiver}.{method}(f"{{x}}")') == ["x"], (receiver, method)


def test_aliases_of_a_console_are_followed() -> None:
    source = (
        "err = Console(stderr=True)\n"
        "printer = err_console if verify else console\n"
        "out = printer\n"
        'err.print(f"{a}")\n'
        'printer.print(f"{b}")\n'
        'out.print(f"{c}")\n'
    )
    assert _exprs(source) == ["a", "b", "c"]


def test_non_console_receivers_are_ignored() -> None:
    source = (
        'typer.echo(f"[red]{exc}[/red]")\n'
        'logger.log(f"{exc}")\n'
        'print(f"[red]{exc}[/red]")\n'
        'table.add_row(f"{exc}")\n'
        'writer.print(f"{exc}")\n'
    )
    assert _exprs(source) == []


def test_non_fstring_first_argument_is_not_checked() -> None:
    source = (
        "console.print(table)\n"
        'console.print("[red]x[/red] " + detail)\n'
        "console.print(*parts)\n"
        'console.print(end="", sep=f"{x}")\n'
        "console.print()\n"
    )
    assert _exprs(source) == []


def test_offenders_are_attributed_to_the_innermost_function() -> None:
    source = (
        'console.print(f"{top}")\n'
        "def outer():\n"
        '    console.print(f"{a}")\n'
        "    @decorate(console.print(f'{deco}'))\n"
        "    def inner():\n"
        '        console.print(f"{b}")\n'
        '    console.print(f"{c}")\n'
        "class Thing:\n"
        "    async def method(self):\n"
        '        self.console.print(f"{d}")\n'
    )
    got = [(o.function, o.expr) for o in find_offenders(source)]
    assert got == [
        ("<module>", "top"),
        ("outer", "a"),
        ("outer", "deco"),
        ("inner", "b"),
        ("outer", "c"),
        ("method", "d"),
    ]


def test_offender_line_points_at_the_field() -> None:
    source = 'x = 1\nconsole.print(\n    f"[b]head[/b] {value}"\n)\n'
    (offender,) = find_offenders(source, "pkg/mod.py")
    assert (offender.path, offender.line, offender.expr) == ("pkg/mod.py", 3, "value")


def test_safe_helper_escapes_markup() -> None:
    from rich.console import Console

    from novafabric.cli._markup import safe

    hostile = "[/red] [link=https://example.invalid]x[/link] [conceal]hidden[/conceal]"
    console = Console(record=True, width=200, color_system=None)
    console.print(f"[red]Error:[/red] {safe(hostile)}")
    assert hostile in console.export_text()
    assert safe(42) == "42"
    assert safe(Path("a[b]")) == "a\\[b]"


# --------------------------------------------------------------------------- ratchet logic


def test_parse_baseline_reads_entries_and_skips_comments() -> None:
    text = "# header\n\nsrc/a.py:f:2\nsrc/a.py:<module>:1\nsrc/b.py:g:3\n"
    assert parse_baseline(text) == {
        ("src/a.py", "f"): 2,
        ("src/a.py", "<module>"): 1,
        ("src/b.py", "g"): 3,
    }


@pytest.mark.parametrize(
    "bad",
    [
        "src/a.py:f",
        "src/a.py:f:zero",
        "src/a.py:f:0",
        ":f:1",
        "src/a.py::1",
        "src/a.py:f:1\nsrc/a.py:f:2",
    ],
)
def test_parse_baseline_rejects_malformed_lines(bad: str) -> None:
    with pytest.raises(BaselineError):
        parse_baseline(bad)


def test_render_then_parse_round_trips() -> None:
    offenders = find_offenders('def f():\n    console.print(f"{a} {b}")\n', "src/x.py")
    assert parse_baseline(render_baseline(offenders)) == {("src/x.py", "f"): 2}
    assert parse_baseline(render_baseline([])) == {}


def test_compare_flags_growth_and_new_files_and_reports_shrinkage() -> None:
    baseline = {("a.py", "f"): 2, ("a.py", "g"): 1, ("b.py", "h"): 4, ("c.py", "k"): 1}
    current = {
        ("a.py", "f"): 1,
        ("a.py", "renamed"): 2,  # moved between functions: a.py total 3 == baseline 3
        ("b.py", "h"): 5,  # grew
        ("d.py", "new"): 1,  # not in the baseline
    }  # c.py fixed entirely
    regressions, improvements = compare_to_baseline(current, baseline)
    assert regressions == [
        "b.py: 5 unescaped field(s), baseline 4",
        "d.py: 1 unescaped field(s), not in the baseline",
    ]
    assert improvements == ["c.py: 0 now, baseline 1 (lower it)"]


def test_compare_is_quiet_when_unchanged() -> None:
    counts = {("a.py", "f"): 2}
    assert compare_to_baseline(counts, dict(counts)) == ([], [])


def _handler(body: str) -> str:
    return f"try:\n    f()\nexcept ValueError as exc:\n    {body}\n"


@pytest.mark.parametrize(
    "body",
    [
        'console.print(f"[red]Error:[/red] {exc}")',
        'err_console.print(f"{exc.reason}")',
        "console.print(str(exc))",
        'console.print("[red]" + str(exc))',
        'console.print("[red]Error:[/red]", exc)',
        'msg = f"failed: {exc}"; console.print(f"[red]{msg}[/red]")',
    ],
)
def test_a_caught_exception_printed_as_markup_is_flagged(body: str) -> None:
    assert len(find_unescaped_errors(_handler(body))) == 1


@pytest.mark.parametrize(
    "body",
    [
        'console.print(f"[red]Error:[/red] {safe(exc)}")',
        "console.print(str(exc), markup=False)",
        "typer.echo(str(exc))",
        'console.print(f"{type(exc).__name__}")',
        'msg = safe(exc); console.print(f"[red]{msg}[/red]")',
        'console.print(f"[red]{shown(exc)}[/red]")',
    ],
)
def test_an_escaped_or_plain_exception_is_not_flagged(body: str) -> None:
    source = "def shown(value):\n    return safe(value)\n" + _handler(body)
    assert find_unescaped_errors(source) == []


# --------------------------------------------------------------------------- the guard


def test_no_cli_error_message_is_parsed_as_markup() -> None:
    """No baseline: an unescaped exception loses ``[extra]`` from an install hint."""
    found = [
        f"{o.path}:{o.line} ({o.function}): {o.expr}"
        for file in sorted(CLI_ROOT.rglob("*.py"))
        for o in find_unescaped_errors(
            file.read_text(encoding="utf-8"), file.relative_to(REPO_ROOT).as_posix()
        )
    ]
    assert not found, "wrap the exception in novafabric.cli._markup.safe():\n  " + "\n  ".join(found)


def test_cli_markup_offenders_do_not_grow() -> None:
    """Ratchet over src/novafabric/cli/: no file may gain an unescaped markup field.

    CALIBRATION: the first baseline was written without running this scan (it was
    derived from a read-only text approximation of the same rules). If this test
    fails on a tree that only adds this guard, replace the baseline with the output
    printed below (or with the regenerate command in the module docstring) once,
    and from then on only ever lower it.
    """
    offenders = scan_tree(CLI_ROOT)
    current = counts_by_function(offenders)
    baseline = parse_baseline(BASELINE_PATH.read_text(encoding="utf-8"))
    regressions, improvements = compare_to_baseline(current, baseline)
    if improvements:
        warnings.warn(
            "CLI markup baseline can be lowered:\n  " + "\n  ".join(improvements),
            stacklevel=1,
        )
    if regressions:
        grown = {line.split(":", 1)[0] for line in regressions}
        detail = "\n".join(
            f"  {o.path}:{o.line} ({o.function}): {{{o.expr}}}"
            for o in offenders
            if o.path in grown
        )
        pytest.fail(
            "Dynamic values inside Rich markup must go through "
            "novafabric.cli._markup.safe() (or pass markup=False):\n  "
            + "\n  ".join(regressions)
            + "\n\nUnescaped fields in those files:\n"
            + detail
            + "\n\nFull baseline for the current tree (calibration only):\n"
            + render_baseline(offenders)
        )


if __name__ == "__main__":
    sys.stdout.write(render_baseline(scan_tree(CLI_ROOT)))
