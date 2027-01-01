# src/novafabric/cli/lineage.py
from __future__ import annotations

import json
import os
from enum import Enum
from pathlib import Path
from typing import Annotated, Any, Optional

import typer
from rich.console import Console
from rich.tree import Tree

from novafabric._capsule_incomplete import (
    NO_MANIFEST,
    RUNNING,
    UNREADABLE,
    folders_without_manifest,
    left_out_message,
    shown_folder_name,
)
from novafabric._oneline import one_line, printable, visible
from novafabric._safe_path import publish_bytes
from novafabric.capsule._manifest_write import sealed_capsule_containing
from novafabric.cli._capsule_check import (
    capsule_problem,
    echo_skipped_lines,
    require_readable_capsule,
    say_broken_seal,
    unusable_seal_problem,
    warn_skipped_lines,
)
from novafabric.cli._lineage_args import check_node_kind
from novafabric.cli._markup import safe
from novafabric.cli._markup import safe as escape
from novafabric.cli._sealed_output import refuse_default_output
from novafabric.lineage._importer import (
    ImportResult,
    index_capsule_lineage,
)
from novafabric.lineage._store import LineageStore
from novafabric.lineage._types import LINEAGE_EDGE_TYPES, node_ref_for_asset
from novafabric.lineage.store import MAX_CHAIN_ROWS

console = Console(emoji=False)


class LineageOutputFormat(str, Enum):
    text = "text"
    json = "json"


lineage_app = typer.Typer(
    name="lineage",
    help="Query and manage the lineage graph for runs, assets, and artifacts.",
    no_args_is_help=True,
)

_KindArg = Annotated[
    Optional[str],
    typer.Option("--kind", callback=check_node_kind, help="Node kind: run|asset|artifact"),
]
_OutputArg = Annotated[
    LineageOutputFormat,
    typer.Option("--output", "-o", help="Output format."),
]
_DepthArg = Annotated[
    int,
    typer.Option("--depth", "-d", min=1, max=1000, help="Max traversal depth"),
]
#: Derived from the edge-type vocabularies (M15): ``nova capture`` writes ``consumed``
#: and ``produced_by``, which a hand-kept list here once rejected.
_VALID_EDGE_TYPES = LINEAGE_EDGE_TYPES

_EdgeTypeArg = Annotated[
    Optional[str],
    typer.Option(
        "--edge-type",
        help=(
            "Walk only edges of these types (comma-separated): "
            + ",".join(sorted(_VALID_EDGE_TYPES))
        ),
    ),
]

_WithFacetsArg = Annotated[
    bool,
    typer.Option(
        "--with-facets",
        help="Print column-level lineage facets on traversed edges (ADR-0090)",
    ),
]


def _facet_console(output: LineageOutputFormat) -> Console:
    """Where the facets go: not stdout when that is a JSON document."""
    return Console(emoji=False, stderr=True) if output == "json" else console


def _render_column_facets(
    store: LineageStore,
    ref: str,
    kind: str | None,
    results: list[dict[str, Any]],
    out: Console,
) -> None:
    """Print column facets carried by edges within the traversal (ADR-0090)."""
    from novafabric.lineage._facets import COLUMN_FACET_KEY

    start = store._node_id_for_ref(ref, kind)
    node_ids = [r["node_id"] for r in results if "node_id" in r]
    if start:
        node_ids.append(start)
    # The facets come from the capsule's lineage.jsonl, which may hold any shape.
    faceted = []
    for edge in store.edges_for_nodes(node_ids):
        stored = edge.get("facets")
        found = stored.get(COLUMN_FACET_KEY) if isinstance(stored, dict) else None
        if not found:
            continue
        usable = [f for f in found if isinstance(f, dict)] if isinstance(found, list) else []
        faceted.append((edge, usable, not isinstance(found, list) or len(usable) < len(found)))
    if not faceted:
        out.print("[dim]No column facets on traversed edges[/dim]")
        return
    out.print("[bold]Column facets:[/bold]")
    for edge, facets, unreadable in faceted:
        out.print(f"  edge [cyan]{safe(edge['edge_type'])}[/cyan] ({safe(edge['edge_id'])}):")
        if unreadable:
            out.print("    [dim]a column facet of this edge is not readable[/dim]")
        for f in facets:
            columns = f.get("columns", [])
            if isinstance(columns, list):
                cols = ", ".join(str(c) for c in columns) or "(row-level)"
            else:
                cols = "(columns not readable)"
            out.print(
                f"    [yellow]{safe(f.get('table'))}[/yellow] "
                f"{safe(f.get('access'))}/{safe(f.get('confidence'))}: {safe(cols)}"
            )


def _parse_edge_types(edge_type: str | None) -> set[str] | None:
    """Parse and validate a comma-separated edge-type filter string.

    Returns a set of validated edge type strings, or None if no filter was
    specified.  Exits with code 1 if any supplied value is unknown.
    """
    if not edge_type:
        return None
    raw = [t.strip() for t in edge_type.split(",") if t.strip()]
    invalid = [t for t in raw if t not in _VALID_EDGE_TYPES]
    if invalid:
        console.print(
            f"[red]x[/red] Unknown edge types: {safe(', '.join(invalid))}. "
            f"Valid: {safe(', '.join(sorted(_VALID_EDGE_TYPES)))}"
        )
        raise typer.Exit(code=1)
    return set(raw)


def _get_store() -> LineageStore:
    return LineageStore(read=True)


def _resolve_ref(store: LineageStore, ref: str, kind: str | None) -> str:
    """The stored ref for *ref* (see :meth:`LineageStore.resolve_ref`)."""
    return store.resolve_ref(ref, kind)


def _is_bare_asset_ref(ref: str) -> bool:
    return "@" in ref and ":" not in ref


def _exit_unknown_ref(ref: str) -> None:
    hint = ""
    if _is_bare_asset_ref(ref):
        hint = (
            " (asset nodes are stored as <registry>:<name>@<version>; tried "
            + node_ref_for_asset("local", ref)
            + ")"
        )
    console.print(f"[red]x[/red] Unknown ref: {safe(ref)}{safe(hint)}", highlight=False)
    raise typer.Exit(code=1)


def _render_nodes_text(nodes: list[dict[str, Any]], title: str) -> None:
    if not nodes:
        console.print(f"[dim]No results for {safe(visible(title))}[/dim]")
        return
    tree = Tree(f"[bold]{safe(visible(title))}[/bold]")
    for n in nodes:
        ref = safe(visible(n["ref"]))
        tree.add(f"[cyan]{safe(visible(n['kind']))}[/cyan]:[yellow]{ref}[/yellow]")
    console.print(tree)


def _warn_cut_by_depth(depth: int) -> None:
    typer.echo(
        f"Warning: partial result, there are more nodes beyond depth {depth} "
        "(raise --depth).",
        err=True,
    )


@lineage_app.command("provenance")
def provenance_cmd(
    ref: Annotated[str, typer.Argument(help="Node ref (run_id, asset ref, etc.)")],
    depth: _DepthArg = 5,
    kind: _KindArg = None,
    output: _OutputArg = LineageOutputFormat.text,
    edge_type: _EdgeTypeArg = None,
    with_facets: _WithFacetsArg = False,
) -> None:
    """Show the upstream provenance chain for a run, asset, or artifact.

    Traces backwards through the lineage graph to show what produced
    the given node.

    Scope: lineage graph.

    \b
    Examples:
      # Show provenance of a run
      nova lineage provenance 01HX...

      # JSON output for scripting
      nova lineage provenance 01HX... --output json

      # Filter to spawned edges only
      nova lineage provenance 01HX... --edge-type spawned
    """
    filter_types = _parse_edge_types(edge_type)
    store = _get_store()
    asked = ref
    ref = _resolve_ref(store, ref, kind)
    # The filter restricts the traversal itself: the rows returned are nodes and
    # carry no edge type, so filtering them afterwards always yielded nothing.
    results = store.provenance(ref=ref, kind=kind, depth=depth, edge_type=filter_types)
    if not results and not store._node_id_for_ref(ref, kind):
        _exit_unknown_ref(asked)
    if output == "json":
        typer.echo(json.dumps(results, indent=2))
    else:
        _render_nodes_text(results, f"Provenance of {ref}")
    if store.cut_by_depth(ref, kind, depth, filter_types, downstream=False):
        _warn_cut_by_depth(depth)
    if with_facets:
        _render_column_facets(store, ref, kind, results, _facet_console(output))


@lineage_app.command("blast-radius")
def blast_radius_cmd(
    ref: Annotated[str, typer.Argument(help="Node ref (run_id, asset ref, etc.)")],
    depth: _DepthArg = 5,
    kind: _KindArg = None,
    output: _OutputArg = LineageOutputFormat.text,
    edge_type: _EdgeTypeArg = None,
    with_facets: _WithFacetsArg = False,
) -> None:
    """Show all downstream nodes that depend on a run or asset.

    Traces forward through the lineage graph. Useful for impact analysis:
    which runs will be affected if this asset is retracted or rolled back?
    An asset that was removed from the registry is named in a note on stderr.

    Scope: lineage graph.

    \b
    Examples:
      # Blast radius of an asset version
      nova lineage blast-radius my-agent@v1.0

      # Blast radius of a specific run
      nova lineage blast-radius 01HX...

      # Limit traversal depth
      nova lineage blast-radius my-agent@v1.0 --depth 3
    """
    filter_types = _parse_edge_types(edge_type)
    store = _get_store()
    asked = ref
    ref = _resolve_ref(store, ref, kind)
    # The filter restricts the traversal itself: the rows returned are nodes and
    # carry no edge type, so filtering them afterwards always yielded nothing.
    results = store.blast_radius(ref=ref, kind=kind, depth=depth, edge_type=filter_types)
    if not results and not store._node_id_for_ref(ref, kind):
        _exit_unknown_ref(asked)
    if output == "json":
        typer.echo(json.dumps(results, indent=2))
    else:
        _render_nodes_text(results, f"Blast radius of {ref}")
    for gone in store.deleted_assets(
        [ref, *(str(n["ref"]) for n in results if n["kind"] == "asset")]
    ):
        typer.echo(f"Note: {printable(gone)} was deleted from the registry.", err=True)
    if store.cut_by_depth(ref, kind, depth, filter_types, downstream=True):
        _warn_cut_by_depth(depth)
    if with_facets:
        _render_column_facets(store, ref, kind, results, _facet_console(output))


@lineage_app.command("replay-chain")
def replay_chain_cmd(
    run_id: Annotated[str, typer.Argument(help="Run ID to trace replay chain from")],
    output: _OutputArg = LineageOutputFormat.text,
) -> None:
    """Trace the replay ancestry of a run from its run ID.

    Shows the sequence of replays that produced this run, ordered by
    step number.

    Scope: lineage graph.

    \b
    Examples:
      nova lineage replay-chain 01HX...
      nova lineage replay-chain 01HX... --output json
    """
    store = _get_store()
    rows = store.replay_chain(run_id=run_id, limit=MAX_CHAIN_ROWS + 1)
    results = rows[:MAX_CHAIN_ROWS]
    if not results and not store.has_node(run_id, "run"):
        # "No chain" about a run the graph never saw is not an answer about it.
        typer.echo(f"Warning: {visible(run_id)} is not a run in the lineage graph.", err=True)
    over_rows = len(rows) > MAX_CHAIN_ROWS
    over_steps = not over_rows and store.replay_chain_cut(run_id, limit=MAX_CHAIN_ROWS + 1)
    if over_rows:
        typer.echo(
            f"Warning: partial result, only the nearest {MAX_CHAIN_ROWS} rows are shown.",
            err=True,
        )
    elif over_steps:
        typer.echo("Warning: partial result, the chain goes on beyond 100 steps.", err=True)
    if output == "json":
        if over_rows or over_steps:
            # The array stays an array, so each row says that the chain was cut.
            results = [{**row, "chain_truncated": True} for row in results]
        typer.echo(json.dumps(results, indent=2))
    else:
        if not results:
            console.print(f"[dim]No replay chain found for {safe(visible(run_id))}[/dim]")
        else:
            tree = Tree(f"[bold]Replay chain from {safe(visible(run_id))}[/bold]")
            for n in results:
                step = n.get("step", "?")
                label = (
                    f"[dim]step {safe(step)}[/dim] "
                    f"[cyan]{safe(visible(n['kind']))}[/cyan]:"
                    f"[yellow]{safe(visible(n['ref']))}[/yellow]"
                )
                tree.add(label)
            console.print(tree)


@lineage_app.command("time-travel")
def time_travel_cmd(
    ref: Annotated[str, typer.Argument(help="Node ref")],
    asof: Annotated[
        str, typer.Option("--asof", help="ISO-8601 UTC timestamp snapshot point")
    ],
    kind: _KindArg = None,
    output: _OutputArg = LineageOutputFormat.text,
) -> None:
    """Show lineage edges as they existed at a specific UTC timestamp.

    Reconstructs the lineage graph state at a past point in time.
    Use ISO-8601 format for --asof (e.g. 2026-05-01T12:00:00Z).

    Scope: lineage graph.

    \b
    Examples:
      # Show lineage snapshot as of 2026-05-01
      nova lineage time-travel my-agent@v1.0 --asof 2026-05-01T12:00:00Z

      # JSON output
      nova lineage time-travel my-agent@v1.0 --asof 2026-05-01T12:00:00Z --output json
    """
    store = _get_store()
    ref = _resolve_ref(store, ref, kind)
    try:
        results = store.time_travel(ref=ref, asof=asof, kind=kind, limit=5001)
    except ValueError as exc:
        console.print(f"x --asof is {exc}", style="red", markup=False, highlight=False)
        raise typer.Exit(code=1) from None
    # Empty means "no edges yet" only for a ref the graph knows.
    if not results and not store.has_node(ref, kind):
        _exit_unknown_ref(ref)
    if len(results) > 5000:
        results = results[:5000]
        typer.echo("Warning: partial result, only the oldest 5000 edges are shown.", err=True)
    if output == "json":
        typer.echo(json.dumps(results, indent=2))
    else:
        if not results:
            console.print(
                f"[dim]No lineage edges for {safe(visible(ref))} as of {safe(visible(asof))}[/dim]"
            )
        else:
            console.print(
                f"[bold]Lineage snapshot for {safe(visible(ref))} "
                f"as of {safe(visible(asof))}:[/bold]"
            )
            for row in results:
                console.print(
                    f"  [cyan]{safe(visible(row['edge_type']))}[/cyan]  "
                    f"{safe(visible(row['source_kind']))}:{safe(visible(row['source_ref']))}  ->  "
                    f"{safe(visible(row['target_kind']))}:{safe(visible(row['target_ref']))}"
                    f"  [dim]{safe(visible(row['created_at']))}[/dim]"
                )


@lineage_app.command("import")
def import_cmd(
    path: Annotated[
        Path,
        typer.Argument(help="Capsule directory or parent runs/ directory"),
    ],
) -> None:
    """Import lineage edges from one or more capsule directories.

    Accepts a single capsule directory or a parent directory containing
    multiple capsule subdirectories. Each capsule's lineage.jsonl is
    indexed into the lineage graph store, under the run_id of its capsule.yaml.
    The folder name is used only when capsule.yaml names no run_id.

    Exits 1 when a capsule's capsule.yaml or lineage.jsonl is damaged: nothing
    is indexed for that capsule (the others are still indexed). So does a folder
    that holds capsule records or a seal and no capsule.yaml; it is named. A
    capture that still runs is named and is not a failure, and neither is a
    capsule with no lineage.jsonl, which is skipped.

    Scope: one or more capsules.

    \b
    Examples:
      # Import from a single capsule
      nova lineage import path/to/my-capsule/

      # Import all capsules in a directory
      nova lineage import ~/novafabric-data/capsules/
    """
    if not path.exists():
        console.print(f"[red]x[/red] Path not found: {safe(path)}")
        raise typer.Exit(code=1)

    # Single capsule dir?
    if (path / "capsule.yaml").exists():
        require_readable_capsule(path, "nova lineage import")
        result = index_capsule_lineage(path)
        _print_import_result(result)
        if result.invalid:
            raise typer.Exit(code=1)
        return

    # Parent runs dir: iterate children
    capsule_dirs = sorted(
        # os.path: Path.exists raises on an unreadable folder before Python 3.14.
        p for p in path.iterdir() if p.is_dir() and os.path.exists(p / "capsule.yaml")
    )
    lost = folders_without_manifest(path)
    if not capsule_dirs:
        _refuse_capsule_without_manifest(path, "nova lineage import")
        if not lost:
            console.print("[yellow]![/yellow] No capsule directories found.")
            return
    from novafabric.trust.novaseal.removed_seal import ConfiguredLog  # noqa: PLC0415

    seal_log = ConfiguredLog()
    failed = False
    for capsule_dir in capsule_dirs:
        problem = capsule_problem(capsule_dir, "nova lineage import")
        if problem is not None:
            typer.echo(f"error: {problem}", err=True)
            failed = True
            continue
        say_broken_seal(capsule_dir, run_log=seal_log)
        result = index_capsule_lineage(capsule_dir)
        _print_import_result(result)
        failed = failed or result.invalid
    said = {
        RUNNING: "note: {}: capture running; not imported",
        NO_MANIFEST: "error: {} holds capsule records but no capsule.yaml; it was not indexed",
        UNREADABLE: "error: {} cannot be read; it was not indexed",
    }
    for name, reason in lost.items():
        typer.echo(said[reason].format(one_line(shown_folder_name(name), 255)), err=True)
    if failed or set(lost.values()) - {RUNNING}:
        raise typer.Exit(code=1)


def _refuse_capsule_without_manifest(path: Path, command: str) -> None:
    """A capsule that lost its capsule.yaml is not an empty runs directory."""
    if (path / "lineage.jsonl").exists():
        require_readable_capsule(path, command)


def _print_import_result(r: ImportResult) -> None:
    # A folder name can hold a newline: neither name may start a line of its own.
    folder = one_line(shown_folder_name(r.folder), 255)
    # The run id is manifest text, not a file name: it can hold what no file name can.
    run_id = folder if r.capsule_run_id == r.folder else one_line(r.capsule_run_id, 255)
    where = f" from {folder}" if r.folder != r.capsule_run_id else ""
    if r.skipped:
        # A warning can quote a run_id or a folder name; the cap is above a whole message.
        msg = one_line(r.warning, 1000) if r.warning else "no lineage.jsonl"
        console.print(
            f"[yellow]![/yellow] skipped {safe(run_id)}{safe(where)} ({escape(msg)})",
            soft_wrap=True,
        )
        return
    console.print(
        f"[green]ok[/green] indexed {safe(run_id)}{safe(where)} "
        f"({escape(r.edges_indexed)} edges, {escape(r.nodes_indexed)} nodes)",
        soft_wrap=True,
    )
    if r.edges_dropped:
        typer.echo(
            f"Warning: {r.edges_dropped} edge(s) that the index had for "
            f"{run_id} are not in this capsule and were removed.",
            err=True,
        )
    if r.run_id_from_folder:
        typer.echo(
            f"Note: the capsule.yaml of {folder} names no run_id; "
            "its folder name is used as the run id.",
            err=True,
        )


@lineage_app.command("export-prov")
def export_prov_cmd(
    capsule_dir: Annotated[
        Path,
        typer.Argument(help="Capsule directory containing lineage.jsonl"),
    ],
    output: Annotated[
        Optional[str],
        typer.Option("--output", "-o", help="Output file path (default: <capsule_dir>/prov.<ext>)"),
    ] = None,
    fmt: Annotated[
        str,
        typer.Option(
            "--format",
            "-f",
            help="Serialization: 'prov-json' (default) or 'prov-n' (W3C PROV-N text).",
        ),
    ] = "prov-json",
) -> None:
    """Export a W3C PROV document from a capsule's lineage graph.

    Two serializations of the same provenance graph are available: PROV-JSON
    (default) and PROV-N (the human-readable notation). Scope: single capsule.

    \b
    Examples:
      # PROV-JSON to the capsule directory (default output path)
      nova lineage export-prov path/to/my-capsule/

      # PROV-N text to a specific file
      nova lineage export-prov path/to/my-capsule/ --format prov-n -o /tmp/prov.provn
    """
    fmt_norm = fmt.strip().lower()
    if fmt_norm not in {"prov-json", "prov-n"}:
        console.print(
            f"[red]x[/red] Unknown --format {safe(repr(fmt))}; choose 'prov-json' or 'prov-n'."
        )
        raise typer.Exit(code=2)

    require_readable_capsule(
        capsule_dir,
        "nova lineage export-prov",
        records=("lineage.jsonl",),
        seal_checked=True,
    )

    try:
        if fmt_norm == "prov-n":
            from novafabric.compliance.export.prov_n import export_prov_n

            rendered = export_prov_n(capsule_dir)
            default_name = "prov.provn"
        else:
            from novafabric.compliance.export.prov_json import export_prov_json

            rendered = json.dumps(export_prov_json(capsule_dir), indent=2)
            default_name = "prov.json"
    except FileNotFoundError as exc:
        console.print(f"[red]x[/red] {safe(exc)}")
        raise typer.Exit(code=1) from exc
    warn_skipped_lines(capsule_dir, ("lineage.jsonl",), "the PROV document")

    out_path = Path(output) if output else capsule_dir / default_name
    if not output:  # a named --output is checked for every command
        refuse_default_output(capsule_dir, default_name)
    # Encoded before the file is opened: a failure here leaves the earlier one.
    publish_bytes(out_path, rendered.encode("utf-8"), chosen=bool(output))
    label = "PROV-N" if fmt_norm == "prov-n" else "PROV-JSON"
    console.print(f"[green]✓[/green] {escape(label)} written to {escape(out_path)}")


def _refuse_failed_seals(capsule_dirs: list[Path]) -> None:
    """Exit 2, naming each, when the seal of any capsule was removed or does not verify."""
    from novafabric.compliance.export._seal_guard import (  # noqa: PLC0415
        CapsuleSealInvalidError,
        seal_is_valid_or_refuse,
    )

    refused = False
    for capsule_dir in capsule_dirs:
        try:
            seal_is_valid_or_refuse(capsule_dir)
        except CapsuleSealInvalidError as exc:
            typer.echo(f"error: {exc}", err=True)
            refused = True
    if refused:
        raise typer.Exit(code=2)


@lineage_app.command("emit-openlineage")
def emit_openlineage_cmd(
    path: Annotated[
        Path,
        typer.Argument(help="Capsule directory or parent runs/ directory"),
    ],
    output: Annotated[
        Optional[str],
        typer.Option("--output", "-o", help="Target: - (stdout), http://..., or file path"),
    ] = None,
    with_facets: Annotated[
        bool,
        typer.Option(
            "--with-facets",
            help="NF-036: attach NovaFabric custom run facets "
            "(novafabric_capsule/eval/policy + executionParameters). Additive.",
        ),
    ] = False,
    otel_correlation: Annotated[
        bool,
        typer.Option(
            "--otel-correlation",
            help="NF-037: also attach the novafabric_otel_correlation facet "
            "(trace_id/span_id) when the capsule records them. Implies --with-facets.",
        ),
    ] = False,
) -> None:
    """Emit OpenLineage events from capsules to stdout, a file, or an HTTP endpoint.

    Scope: single capsule or a directory of capsules. Exits 1 and emits nothing
    when any of them has a damaged capsule.yaml, and 2 when the seal of any was
    removed or does not verify. In a directory, a folder that holds capsule
    records or a seal and no capsule.yaml, or cannot be read, is named on stderr;
    the other capsules are emitted and the exit code is 1. A capture that still
    runs is named and does not change the exit code.

    A line of lineage.jsonl that cannot be read is left out and counted in a
    warning on stderr; the exit code stays 0.

    \b
    Examples:
      # Print OpenLineage events to stdout
      nova lineage emit-openlineage path/to/my-capsule/

      # Post to a Marquez server
      nova lineage emit-openlineage path/to/my-capsule/ --output http://localhost:5000

      # Write to an NDJSON file
      nova lineage emit-openlineage path/to/my-capsule/ --output events.ndjson

      # Attach NovaFabric custom facets (capsule/eval/policy) + OTel correlation
      nova lineage emit-openlineage path/to/my-capsule/ --with-facets --otel-correlation
    """
    if not path.exists():
        console.print(f"[red]x[/red] Path not found: {safe(path)}")
        raise typer.Exit(code=1)

    # Collect capsule dirs
    lost: dict[str, str] = {}
    if (path / "capsule.yaml").exists():
        capsule_dirs = [path]
    else:
        capsule_dirs = sorted(
            p for p in path.iterdir()
            # os.path: Path.exists raises on an unreadable folder before Python 3.14.
            if p.is_dir() and os.path.exists(p / "capsule.yaml")
        )
        lost = folders_without_manifest(path)
    incomplete = bool(set(lost.values()) - {RUNNING})

    if not capsule_dirs:
        _refuse_capsule_without_manifest(path, "nova lineage emit-openlineage")
    for name, reason in lost.items():  # stderr: stdout can be the events
        kind = "note" if reason == RUNNING else "error"
        typer.echo(f"{kind}: {left_out_message(name, reason)}", err=True)
    if not capsule_dirs:
        if incomplete:
            raise typer.Exit(code=1)
        console.print("[yellow]![/yellow] No capsule directories found.")
        raise typer.Exit(code=0)

    from novafabric.lineage._openlineage import (
        OPENLINEAGE_EVENTS,
        build_events_from_capsule,
        unexportable_reason,
    )

    # Checked before anything is sent, so a damaged capsule leaves no part of a batch.
    damaged = [(d, why) for d in capsule_dirs if (why := unexportable_reason(d))]
    for capsule_dir, why in damaged:
        typer.echo(f"error: damaged capsule: {why}: {capsule_dir}", err=True)
    unread = [why for d in capsule_dirs if (why := unusable_seal_problem(d))]
    for why in unread:
        typer.echo(f"error: {why}", err=True)
    if damaged or unread:
        raise typer.Exit(code=1)
    _refuse_failed_seals(capsule_dirs)
    from novafabric.compliance.export._seal_guard import sealed_view  # noqa: PLC0415

    # Resolve effective target
    if output is not None:
        target = output
    else:
        url_env = os.environ.get("OPENLINEAGE_URL", "")
        file_env = os.environ.get("OPENLINEAGE_FILE", "")
        target = url_env or file_env or "-"
        if target == file_env and file_env and sealed_capsule_containing(Path(file_env)):
            typer.echo(
                f"✗ OPENLINEAGE_FILE {file_env} is in a sealed capsule; nothing was written.",
                err=True,
            )
            raise typer.Exit(code=1)

    from http.client import HTTPException  # noqa: PLC0415 — a malformed URL or answer

    from novafabric._oneline import PATH_LIMIT, one_line  # noqa: PLC0415
    from novafabric.lineage._ol_transport import emit_to

    effective_facets = with_facets or otel_correlation
    shown = target
    if target.startswith(("http://", "https://")):
        from novafabric.events.hygiene import redact_url

        shown = redact_url(target)  # userinfo, path and query can carry a token
    delivered = 0
    for capsule_dir in capsule_dirs:
        skipped: dict[str, int] = {}
        # Without a file the seal does not cover, which a note then names.
        with sealed_view(capsule_dir) as view:
            events = build_events_from_capsule(
                view,
                with_facets=effective_facets,
                with_otel_correlation=otel_correlation,
                skipped=skipped,
            )
        echo_skipped_lines(capsule_dir, skipped, OPENLINEAGE_EVENTS)
        try:
            emit_to(events, target)
        except (OSError, ValueError, HTTPException) as exc:  # URLError is an OSError
            # Say what reached the target, not a traceback (review cli-b-16).
            # A server chooses its status line, so its text stays on one line.
            reason = one_line(str(exc).strip(), PATH_LIMIT)
            if shown != target:
                from novafabric.lineage._ol_transport import _http_failure_reason

                reason = _http_failure_reason(exc)  # str(exc) can quote the URL
            typer.echo(
                f"✗ {capsule_dir.name}: delivery to {shown} failed: {reason}. "
                f"{delivered} capsule(s) delivered before it; later capsules not sent.",
                err=True,
            )
            raise typer.Exit(code=1) from None
        delivered += 1
        if target != "-":
            console.print(
                f"[green]✓[/green] {escape(capsule_dir.name)} ({len(events)} events → "
                f"{escape(shown)})"
            )
    if incomplete:
        raise typer.Exit(code=1)


# Graph-intelligence cohort commands (ADR-0212/0213/0214) live in their own
# modules; registration is one line each to keep this shared file merge-safe.
from novafabric.cli.lineage_export_graph import export_graph_cmd  # noqa: E402
from novafabric.cli.lineage_metrics import metrics_cmd  # noqa: E402
from novafabric.cli.lineage_root_cause import root_cause_cmd  # noqa: E402

lineage_app.command("metrics")(metrics_cmd)
lineage_app.command("root-cause")(root_cause_cmd)
lineage_app.command("export-graph")(export_graph_cmd)

# Cluster-scale NATS consumer daemon (cap-006, ADR-0061/0066/0219, experimental).
from novafabric.cli.lineage_consume import consume_cmd  # noqa: E402

lineage_app.command("consume")(consume_cmd)
