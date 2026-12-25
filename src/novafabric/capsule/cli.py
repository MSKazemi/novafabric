# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""CLI commands for Phase 3 parent/child capsule operations.

Commands added (FR-06, FR-09, FR-13, FR-27):
  nova new-run-id              — print a fresh ULID (FR-27)
  nova run validate-distributed — validate distributed run (FR-06)
  nova show --with-children    — show parent + children tree (FR-13)
  nova lineage --edge-types    — filtered lineage traversal (FR-09)
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Any, Optional

import typer
from rich.console import Console
from rich.tree import Tree

from novafabric._capsule_fs import read_capsule_member_or_none, read_required_capsule_member
from novafabric._lines import split_lines
from novafabric.capsule.ulid_util import new_ulid
from novafabric.cli._markup import safe
from novafabric.cli._markup import safe as escape
from novafabric.cli._path_arg import require_directory

console = Console(emoji=False)

#: Appended to a capsule whose parent and role no seal vouches for: it is sealed, and
#: the seal does not cover its ``capsule.json`` (``nova run show``).
_UNVERIFIED = " [yellow](unverified)[/yellow]"
#: Appended to a capsule with no seal when others shown beside it are sealed: nothing
#: signed vouches for its place in the tree. Not shown when nothing in the tree is sealed.
_UNSEALED = " [yellow](unsealed)[/yellow]"


def _trust_mark(verified: bool | None, *, sealed_tree: bool, synthetic: bool = False) -> str:
    """The mark for a capsule whose parent and role rest on no signed content."""
    if verified is False:
        return _UNVERIFIED
    if verified is None and sealed_tree and not synthetic:
        return _UNSEALED
    return ""

capsule_phase3_app = typer.Typer(
    name="capsule-phase3",
    help="Phase 3 parent/child capsule operations",
    no_args_is_help=True,
)


def _manifest_object_or_exit(text: str, capsule_dir: Path) -> dict[str, Any]:
    """Parse capsule.json *text* as a JSON object, or print one error and exit 1.

    Malformed JSON (``JSONDecodeError``) and valid JSON that is not an object
    (``AttributeError`` on ``.get``) were both tracebacks.
    """
    try:
        data = json.loads(text)
    except ValueError as exc:
        console.print(
            f"[red]x[/red] capsule.json in {escape(str(capsule_dir))} is not valid JSON: "
            f"{escape(str(exc))}"
        )
        raise typer.Exit(code=1) from exc
    if not isinstance(data, dict):
        console.print(
            f"[red]x[/red] capsule.json in {escape(str(capsule_dir))} is not a JSON object"
        )
        raise typer.Exit(code=1)
    return data


@capsule_phase3_app.command("new-run-id")
def new_run_id_cmd() -> None:
    """Print a fresh run ID (ULID) for use as NOVAFABRIC_GLOBAL_RUN_ID.

    `nova capture` puts that ID on its --emit-spool events, not in the capsule.
    Only a program that calls the prototype distributed writer records it in
    its capsules.

    Scope: generates a local ID (no network, no storage).

    \b
    Examples:
      # Get a run ID
      nova new-run-id

      # Give the spool events of several captures one ID
      export NOVAFABRIC_GLOBAL_RUN_ID=$(nova new-run-id)
      nova capture --emit-spool python agent.py
    """
    typer.echo(new_ulid())


@capsule_phase3_app.command("validate-distributed")
def validate_distributed_cmd(
    capsule_dir: Annotated[
        Path,
        typer.Argument(help="Path to the parent capsule directory"),
    ],
    parent_run_id: Annotated[
        str,
        typer.Option("--parent-run-id", help="Parent run_id to validate"),
    ] = "",
) -> None:
    """Validate a distributed multi-worker run and report child capsule status.

    Reads the parent's capsule.json: its status and its child counts
    (children_expected, children_arrived). A parent marked COMPLETE whose
    counts disagree (fewer children arrived than expected, or none at all
    in a dynamic world) is reported as FAILED, never COMPLETE. The child
    capsules themselves are not opened.

    Exit codes: 0=COMPLETE, 1=FAILED, 2=PARTIALLY_COMPLETE, 3=RUNNING (not finished).

    Scope: single parent run (validates all child capsules).

    \b
    Examples:
      nova run validate-distributed path/to/parent-capsule/
      nova run validate-distributed path/to/capsule/ --parent-run-id 01HX...
    """
    from novafabric.capsule.validator import DistributedCapsuleValidator

    if not capsule_dir.is_dir():
        console.print(f"[red]x[/red] Not a directory: {safe(capsule_dir)}")
        raise typer.Exit(code=1)

    # Never through a link or into a FIFO: present but unusable raises
    # CapsuleRequiredFileError (exit 2), never a verdict on a stand-in.
    manifest_text = read_required_capsule_member(
        capsule_dir / "capsule.json", operation="nova run validate-distributed"
    )
    if manifest_text is None:
        console.print(f"[red]x[/red] capsule.json not found in {safe(capsule_dir)}")
        raise typer.Exit(code=1)

    # Parsed even with --parent-run-id: the validator reads the same file, and
    # malformed JSON there was a traceback, not a clean exit.
    data = _manifest_object_or_exit(manifest_text, capsule_dir)
    if not parent_run_id:
        parent_run_id = data.get("run_id", "unknown")

    validator = DistributedCapsuleValidator(capsule_dir)
    result = validator.validate_distributed(parent_run_id)

    status_color = {
        "COMPLETE": "green",
        "PARTIALLY_COMPLETE": "yellow",
        "FAILED": "red",
        "RUNNING": "blue",
    }.get(result.status, "white")

    console.print(
        f"[{status_color}]{result.status}[/{status_color}] {safe(result.message)}"
    )
    raise typer.Exit(code=result.exit_code)


@capsule_phase3_app.command("show")
def show_cmd(
    capsule_dir: Annotated[
        Path,
        typer.Argument(help="Path to spool directory or parent capsule directory"),
    ],
    run_id: Annotated[
        str,
        typer.Option("--run-id", help="Parent run_id to show"),
    ] = "",
    with_children: Annotated[
        bool,
        typer.Option("--with-children", help="Show child capsules in tree view"),
    ] = False,
    output: Annotated[
        str,
        typer.Option("--output", "-o", help="Output format: text|json"),
    ] = "text",
) -> None:
    """Show a parent capsule and optionally its child capsule tree.

    Scope: single parent capsule (reads from the spool directory).

    \b
    Examples:
      nova run show path/to/spool/ --run-id 01HX...
      nova run show path/to/parent-capsule/ --with-children
      nova run show path/to/parent-capsule/ --with-children --output json
    """
    from novafabric.capsule.tree_assembler import CapsuleTreeAssembler

    if not capsule_dir.is_dir():
        console.print(f"[red]x[/red] Not a directory: {safe(capsule_dir)}")
        raise typer.Exit(code=1)

    # Determine spool dir and run_id
    manifest_text = (
        None if run_id
        else read_required_capsule_member(capsule_dir / "capsule.json", operation="nova run show")
    )
    if manifest_text is not None and not run_id:
        # capsule_dir IS the capsule dir itself
        data = _manifest_object_or_exit(manifest_text, capsule_dir)
        run_id = data.get("run_id", "")
        spool_dir = capsule_dir.parent
    elif run_id:
        spool_dir = capsule_dir
    else:
        console.print(
            "[red]x[/red] Specify --run-id or point to a capsule directory"
        )
        raise typer.Exit(code=1)

    assembler = CapsuleTreeAssembler(spool_dir)

    if with_children:
        from novafabric.capsule.tree_assembler import (
            CyclicLineageError,
            TreeDepthExceededError,
        )

        try:
            tree_result = assembler.assemble_tree(run_id, verify_membership=True)
        except (CyclicLineageError, TreeDepthExceededError) as exc:
            console.print(f"[red]x[/red] {escape(str(exc))}")
            raise typer.Exit(code=1) from exc
        if output == "json":
            def _node_dict(n: object) -> dict[str, Any]:
                from novafabric.capsule.tree_assembler import CapsuleNode
                assert isinstance(n, CapsuleNode)
                return {
                    "run_id": n.run_id,
                    "status": n.status,
                    "capsule_role": n.capsule_role,
                    "is_synthetic": n.is_synthetic,
                    "membership_verified": n.membership_verified,
                    "children": [_node_dict(c) for c in n.children],
                }
            typer.echo(json.dumps(_node_dict(tree_result.root), indent=2))
        else:
            shown = [tree_result.root, *tree_result.orphan_children]
            for node in shown:  # grows as it is walked: every descendant
                shown.extend(node.children)
            sealed_tree = any(node.membership_verified is not None for node in shown)
            rich_tree = Tree(
                f"[bold]{safe(tree_result.root.run_id)}[/bold] "
                f"[dim]{safe(tree_result.root.status)}[/dim]"
                + (" [yellow](synthetic)[/yellow]" if tree_result.root.is_synthetic else "")
                + _trust_mark(
                    tree_result.root.membership_verified,
                    sealed_tree=sealed_tree,
                    synthetic=tree_result.root.is_synthetic,
                )
            )

            def _add_children(t: object, node: object) -> None:
                from rich.tree import Tree as RichTree

                from novafabric.capsule.tree_assembler import CapsuleNode
                assert isinstance(node, CapsuleNode)
                assert isinstance(t, RichTree)
                for child in node.children:
                    label = (
                        f"[cyan]{safe(child.capsule_role)}[/cyan] "
                        f"{safe(child.run_id)} "
                        f"[dim]{safe(child.status)}[/dim]"
                        + _trust_mark(
                            child.membership_verified,
                            sealed_tree=sealed_tree,
                            synthetic=child.is_synthetic,
                        )
                    )
                    subtree = t.add(label)
                    _add_children(subtree, child)

            _add_children(rich_tree, tree_result.root)

            for orphan in tree_result.orphan_children:
                rich_tree.add(
                    f"[yellow]orphan[/yellow] {safe(orphan.run_id)} "
                    f"[dim]parent: unknown[/dim]"
                    + _trust_mark(
                        orphan.membership_verified,
                        sealed_tree=sealed_tree,
                        synthetic=orphan.is_synthetic,
                    )
                )

            console.print(rich_tree)
            console.print(
                f"  Total: [bold]{tree_result.total_nodes}[/bold] nodes"
            )
    else:
        children = assembler.get_children(run_id, verify_membership=True)
        if output == "json":
            typer.echo(json.dumps(children, indent=2))
        else:
            console.print(f"[bold]Children of[/bold] {safe(run_id)}:")
            if not children:
                console.print("  [dim](none)[/dim]")
            sealed_tree = assembler.is_sealed(run_id) or any(
                c.get("membership_verified") is not None for c in children
            )
            for c in children:
                console.print(
                    f"  [cyan]{safe(c.get('capsule_role', '?'))}[/cyan] "
                    f"{safe(c.get('run_id'))} "
                    f"[dim]{safe(c.get('status'))}[/dim]"
                    + _trust_mark(c.get("membership_verified"), sealed_tree=sealed_tree)
                )


@capsule_phase3_app.command("lineage")
def lineage_cmd(
    run_id: Annotated[str, typer.Argument(help="Run ID to query lineage for")],
    spool_dir: Annotated[
        Path,
        typer.Option(
            "--spool-dir", help="Capsule spool directory"
        ),
    ] = Path("."),
    edge_types: Annotated[
        Optional[str],
        typer.Option(
            "--edge-types",
            help=(
                "Comma-separated edge types to filter: "
                "contains,spawned,delegated_to,replayed_from"
            ),
        ),
    ] = None,
    output: Annotated[
        str,
        typer.Option("--output", "-o", help="Output format: text|json"),
    ] = "text",
) -> None:
    """Show lineage edges for a distributed run, with optional edge-type filtering.

    Scope: single parent run (reads lineage.jsonl from the spool directory).

    \b
    Examples:
      nova run lineage 01HX... --spool-dir path/to/spool/
      nova run lineage 01HX... --edge-types delegated_to
      nova run lineage 01HX... --output json
    """
    require_directory(spool_dir, "--spool-dir", must_exist=True)
    from novafabric.capsule.schema import EdgeType

    # Parse edge type filter
    filter_types: set[str] | None = None
    if edge_types:
        raw_types = [t.strip() for t in edge_types.split(",") if t.strip()]
        valid_values = {e.value for e in EdgeType}
        invalid = [t for t in raw_types if t not in valid_values]
        if invalid:
            console.print(
                f"[red]x[/red] Unknown edge types: {safe(', '.join(invalid))}. "
                f"Valid: {', '.join(sorted(valid_values))}"
            )
            raise typer.Exit(code=1)
        filter_types = set(raw_types)

    # Scan spool for lineage edges involving this run_id
    edges: list[dict[str, Any]] = []
    if spool_dir.is_dir():
        for entry in sorted(spool_dir.iterdir()):
            if not entry.is_dir():
                continue
            lineage_path = entry / "lineage.jsonl"
            if not lineage_path.exists():
                continue
            capsule_text = (
                read_capsule_member_or_none(lineage_path, operation="nova capsule") or ""
            )
            for line in split_lines(capsule_text):
                line = line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    continue
                # A valid JSON line that is not an edge object (a list, a
                # number) was an AttributeError traceback; skip it like a
                # malformed line.
                if not isinstance(record, dict):
                    continue
                src = record.get("source_run_id", "")
                tgt = record.get("target_run_id", "")
                if run_id not in (src, tgt):
                    continue
                et = record.get("edge_type", "contains")
                # An unhashable edge_type (a list) raised TypeError on the
                # set lookup; a non-string type can never match the filter.
                if filter_types and (not isinstance(et, str) or et not in filter_types):
                    continue
                edges.append(record)

    if output == "json":
        typer.echo(json.dumps(edges, indent=2))
    else:
        if not edges:
            console.print(
                f"[dim]No lineage edges found for {safe(run_id)}"
                + (f" (filter: {safe(edge_types)})" if edge_types else "")
                + "[/dim]"
            )
            return
        console.print(
            f"[bold]Lineage edges for[/bold] {run_id}"
            + (f" [dim](filter: {edge_types})[/dim]" if edge_types else "") + ":"
        )
        for e in edges:
            src = e.get("source_run_id", "?")
            tgt = e.get("target_run_id", "?")
            et = e.get("edge_type", "?")
            console.print(
                f"  [cyan]{safe(et)}[/cyan]  {safe(src)} → {safe(tgt)}"
            )
