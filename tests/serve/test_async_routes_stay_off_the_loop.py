"""No ``async def`` of either server parses a capsule or walks a tree on the loop.

One such call stops every other request. A call is found when it is written in the body
of an ``async def``: handed to a thread (``off_loop.in_thread(fn, ...)``) or put in a
nested ``def`` or ``lambda`` it is not. A helper that reads inside itself is not seen
unless it is named below, so a new slow helper must be added to :data:`SLOW`.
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
        "_resolve_run_or_replay",
        "_resolve_sealed_capsule",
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
