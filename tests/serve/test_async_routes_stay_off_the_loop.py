"""No ``async def`` of either server parses a capsule or walks a tree on the loop.

One such call stops every other request. A call is found when it is written in the body
of an ``async def``: handed to a thread (``off_loop.in_thread(fn, ...)``) or put in a
nested ``def`` or ``lambda`` it is not. A helper that reads inside itself is seen when
it is named in :data:`SLOW`. For a capsule manifest it need not be: the second check
follows the functions of the package that a handler calls, down to a manifest parser. It
follows names, modules, and the methods of ``self`` and of a module-level instance, not
of any other object.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

SRC = Path(__file__).parents[2] / "src" / "novafabric"
PACKAGES = ("serve", "server", "collector_app")

#: Names of calls that read a capsule, a document file or a directory tree.
SLOW = frozenset(
    {
        # documents and capsule files
        "safe_load",
        "safe_load_capsule",
        "read_text",
        "read_bytes",
        "read_capsule_manifest",
        "read_capsule_text",
        "read_required_capsule_text",
        "load_capsule_manifest",
        "load_full_capsule",
        "load_jsonl_counted",
        "load_receipts_strict",
        "load_profile_confined",
        "read_lineage_edges",
        "read_logical_model_calls",
        "count_skipped_lines",
        "capsule_content_digest",
        "verify_capsule",
        "verify_ledger",
        "verify_sod",
        # work that reads a capsule or the store inside
        "analyze_recent",
        "broken_seal",
        "compute_conservation",
        "folders_without_manifest",
        "import_capsule_dir",
        "index_capsule_lineage",
        "ingest_all",
        "ingest_confined",
        "ingest_one",
        "locate",
        # trees
        "rglob",
        "iterdir",
        "scandir",
        "walk",
        "iter_capsule_dirs",
        "discover_capsule_dirs",
        "discover_ingestable_dirs",
        "assemble_tree",
        # a run asked for by its manifest run_id reads every manifest of the store
        "_capsule_target",
        "_resolve_capsule",
        "_resolve_run_id",
        "_resolve_run_or_replay",
        "_resolve_sealed_capsule",
        # up to 8 MiB of the audit log, parsed
        "read_recent_tail",
        "resolve_capsule",
        # exporters
        "build_aibom",
        "build_annex_iv_document",
        "build_card",
        "build_nis2_report",
        "build_proof",
        "build_report",
        "build_ropa_entry",
        "collect_evidence",
        "export_c2pa",
        "export_prov_json",
        "validate_distributed",
    }
)

#: ``(file, function, call)`` that stays on the loop, and why.
ALLOWED = {
    ("serve/app.py", "collector_status_endpoint", "read_text"): "a small status file",
    ("serve/app.py", "_lifespan", "ingest_all"): "startup: nothing is served until it returns",
}


#: What parses a capsule manifest. ``safe_load`` counts in a function that names the file.
PARSERS = frozenset(
    {"parse_manifest_bytes", "safe_load_capsule", "read_capsule_manifest", "load_capsule_manifest"}
)

#: ``(file, function, helper)`` that may reach a parser from the loop, and why.
ALLOWED_TO_REACH = {
    ("serve/app.py", "report_run_history", "iter_run_history_csv"): (
        "a generator: StreamingResponse reads it in a thread"
    ),
}

Key = tuple[str, str]


def _own_calls(function: ast.AST) -> list[ast.Call]:
    """The calls that run when *function* does: none of a nested ``def`` or ``lambda``."""
    calls: list[ast.Call] = []
    stack = list(ast.iter_child_nodes(function))
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            continue
        if isinstance(node, ast.Call):
            calls.append(node)
        stack.extend(ast.iter_child_nodes(node))
    return calls


class CallGraph:
    """The functions of ``{module: source}`` and which of them can parse a manifest."""

    def __init__(self, sources: dict[str, str]) -> None:
        self.functions: dict[Key, ast.FunctionDef | ast.AsyncFunctionDef] = {}
        self._named: dict[Key, list[Key]] = {}
        self._imports: dict[str, dict[str, tuple[str, str | None]]] = {}
        #: ``(module, name)`` of each ``name = Class()`` at module level, to the class.
        self._instances: dict[Key, str] = {}
        for module, source in sources.items():
            self._add(module, ast.parse(source))
        self.calls = {key: _own_calls(node) for key, node in self.functions.items()}
        self.parses = self._closure(sources)

    def _add(self, module: str, tree: ast.Module) -> None:
        imports = self._imports.setdefault(module, {})
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                for alias in node.names:
                    imports[alias.asname or alias.name] = (node.module, alias.name)
        for node in tree.body:
            if (
                isinstance(node, ast.Assign)
                and isinstance(node.value, ast.Call)
                and isinstance(node.value.func, ast.Name)
            ):
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        self._instances[(module, target.id)] = node.value.func.id

        def visit(node: ast.AST, prefix: str) -> None:
            for child in ast.iter_child_nodes(node):
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    self.functions[(module, prefix + child.name)] = child
                    self._named.setdefault((module, child.name), []).append(
                        (module, prefix + child.name)
                    )
                    visit(child, f"{prefix}{child.name}.")
                elif isinstance(child, ast.ClassDef):
                    visit(child, f"{child.name}.")
                else:
                    visit(child, prefix)

        visit(tree, "")

    def resolve(self, module: str, call: ast.Call) -> list[Key]:
        func = call.func
        if isinstance(func, ast.Name):
            where, name = module, func.id
            for _ in range(4):  # a name handed on by another module
                if (where, name) in self._named:
                    return self._named[(where, name)]
                source, imported = self._imports.get(where, {}).get(name, (None, None))
                if source is None or imported is None:
                    break
                where, name = source, imported
            return []
        if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
            if func.value.id == "self":
                return self._named.get((module, func.attr), [])
            holder = module, func.value.id
            if holder not in self._instances:
                holder = self._imports.get(module, {}).get(func.value.id, (module, None))
            if holder in self._instances:
                method = (holder[0], f"{self._instances[holder]}.{func.attr}")
                return [method] if method in self.functions else []
            source, imported = self._imports.get(module, {}).get(func.value.id, (None, None))
            if source is not None:
                return self._named.get((f"{source}.{imported}", func.attr), [])
        return []

    def _closure(self, sources: dict[str, str]) -> set[Key]:
        lines = {module: source.splitlines() for module, source in sources.items()}

        def names_the_manifest(key: Key) -> bool:
            node = self.functions[key]
            return "capsule.yaml" in "\n".join(lines[key[0]][node.lineno - 1 : node.end_lineno])

        parses = {
            key
            for key, calls in self.calls.items()
            for call in calls
            if _called(call) in PARSERS
            or (_called(call) == "safe_load" and names_the_manifest(key))
        }
        targets = {
            key: {t for call in calls for t in self.resolve(key[0], call)}
            for key, calls in self.calls.items()
        }
        while True:
            more = {
                key
                for key, called in targets.items()
                if key not in parses
                and any(
                    t in parses and not isinstance(self.functions[t], ast.AsyncFunctionDef)
                    for t in called
                )
            }
            if not more:
                return parses
            parses |= more

    def on_the_loop(self, module: str) -> set[tuple[str, str]]:
        """``(async function, helper)`` of *module* whose helper reaches a parser."""
        found: set[tuple[str, str]] = set()
        for (where, qualified), node in self.functions.items():
            if where != module or not isinstance(node, ast.AsyncFunctionDef):
                continue
            for call in self.calls[(where, qualified)]:
                name = _called(call)
                if name is None:
                    continue
                reached = any(
                    t in self.parses
                    and not isinstance(self.functions[t], ast.AsyncFunctionDef)
                    for t in self.resolve(module, call)
                )
                if reached or name in PARSERS:
                    found.add((node.name, name))
        return found


def _called(node: ast.Call) -> str | None:
    if isinstance(node.func, ast.Name):
        return node.func.id
    if isinstance(node.func, ast.Attribute):
        return node.func.attr
    return None


def slow_calls(source: str) -> set[tuple[str, str]]:
    """``(async function, call)`` for each slow call that runs on the event loop."""
    found: set[tuple[str, str]] = set()

    def visit(node: ast.AST, running_in: str | None) -> None:
        for child in ast.iter_child_nodes(node):
            inside = running_in
            if isinstance(child, ast.AsyncFunctionDef):
                inside = child.name
            elif isinstance(child, (ast.FunctionDef, ast.Lambda)):
                inside = None
            elif inside is not None and isinstance(child, ast.Call):
                name = _called(child)
                if name in SLOW:
                    found.add((inside, name))
            visit(child, inside)

    visit(ast.parse(source), None)
    return found


def test_no_async_function_reads_a_capsule_on_the_loop() -> None:
    found = {
        (path.relative_to(SRC).as_posix(), function, call)
        for package in PACKAGES
        for path in sorted((SRC / package).rglob("*.py"))
        for function, call in slow_calls(path.read_text(encoding="utf-8"))
    }

    new = sorted(found - set(ALLOWED))
    assert not new, (
        f"these calls stop every other request: {new}. Use off_loop.in_thread, "
        "off_loop.one_at_a_time, off_loop.manifest_turn or @off_loop.whole_handler."
    )
    stale = sorted(set(ALLOWED) - found)
    assert not stale, f"take these off ALLOWED: {stale}"


@pytest.mark.parametrize(
    ("body", "seen"),
    [
        ("yaml.safe_load(text)", True),
        ("sorted(root.rglob('*'))", True),
        ("await off_loop.in_thread(yaml.safe_load, text)", False),
        ("await off_loop.one_at_a_time(lambda: yaml.safe_load(text))", False),
        ("def job():\n        yaml.safe_load(text)\n    await in_thread(job)", False),
    ],
    ids=["parse", "walk", "handed-over", "lambda", "nested-def"],
)
def test_the_guard_sees_only_what_runs_on_the_loop(body: str, seen: bool) -> None:
    source = f"async def route(text, root):\n    {body}\n"

    assert bool(slow_calls(source)) is seen


def _module_name(path: Path) -> str:
    parts = ("novafabric", *path.relative_to(SRC).with_suffix("").parts)
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def test_no_async_function_reaches_a_manifest_parser_on_the_loop() -> None:
    paths = {_module_name(p): p for p in sorted(SRC.rglob("*.py"))}
    graph = CallGraph({m: p.read_text(encoding="utf-8") for m, p in paths.items()})
    found = {
        (path.relative_to(SRC).as_posix(), function, helper)
        for module, path in paths.items()
        if path.relative_to(SRC).parts[0] in PACKAGES
        for function, helper in graph.on_the_loop(module)
    }

    new = sorted(found - set(ALLOWED_TO_REACH))
    assert not new, (
        f"these calls can parse a capsule manifest on the event loop: {new}. "
        "Hand them to off_loop.in_thread or off_loop.one_at_a_time."
    )
    stale = sorted(set(ALLOWED_TO_REACH) - found)
    assert not stale, f"take these off ALLOWED_TO_REACH: {stale}"


@pytest.mark.parametrize(
    ("body", "seen"),
    [
        ("job(x)", True),
        ("helpers.load(x)", True),
        ("await off_loop.in_thread(job, x)", False),
        ("await off_loop.one_at_a_time(lambda: job(x))", False),
        ("other(x)", False),
        ("helpers.index.find(x)", False),
        ("index.find(x)", True),
    ],
    ids=[
        "through-two",
        "module-attribute",
        "handed-over",
        "lambda",
        "no-parser",
        "attribute-chain-not-followed",
        "module-instance",
    ],
)
def test_the_second_guard_follows_helpers_to_a_parser(body: str, seen: bool) -> None:
    graph = CallGraph(
        {
            "p.helpers": (
                "def load(x):\n    return safe_load_capsule(x)\n"
                "def other(x):\n    return x\n"
                "class Index:\n    def find(self, x):\n        return load(x)\n"
                "index = Index()\n"
            ),
            "p.route": (
                "from p.helpers import index, load, other\nfrom p import helpers\n"
                "def job(x):\n    return load(x)\n"
                f"async def route(x):\n    {body}\n"
            ),
        }
    )

    assert bool(graph.on_the_loop("p.route")) is seen
