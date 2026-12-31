# src/novafabric/cli/memory.py
"""`nova memory` — memory provenance queries (ADR-0143 P1, NF-111/NF-114)."""

from __future__ import annotations

import json
from enum import Enum
from pathlib import Path
from typing import Annotated, Any

import typer
from rich.console import Console
from rich.table import Table

from novafabric._capsule_fs import CapsuleRequiredFileError, read_required_capsule_text
from novafabric._lines import split_lines
from novafabric.capture.events import MemoryOperationEvent
from novafabric.cli._capsule_check import require_readable_capsule
from novafabric.cli._markup import safe
from novafabric.cli._output import emit_json
from novafabric.lineage.memory import edges_for_events, readers_of, writers_of

console = Console(emoji=False)
err_console = Console(emoji=False, stderr=True)

MEMORY_EVENTS_FILE = "memory_operations.jsonl"


class MemoryOutputFormat(str, Enum):
    text = "text"
    json = "json"


memory_app = typer.Typer(
    name="memory",
    help="Query memory provenance: who wrote a memory item, and who read it.",
    no_args_is_help=True,
)

_CapsuleArg = Annotated[Path, typer.Argument(help="Path to a capsule directory.")]
_OutputArg = Annotated[
    MemoryOutputFormat, typer.Option("--output", "-o", help="Output format.")
]
_KeyArg = Annotated[str, typer.Option("--key", "-k", help="Memory key to trace.")]
# NOTE: no --namespace flag. `novafabric.lineage.memory` can namespace memory
# node refs, but a CLI flag would be applied to both edge construction and the
# subsequent query, so it would cancel out and could never change the answer.
# Namespacing belongs to whoever records the events, not to the reader.


def events_of_text(text: str) -> tuple[list[MemoryOperationEvent], int]:
    """The memory operations of *text*, and how many of its lines are not one."""
    events: list[MemoryOperationEvent] = []
    skipped = 0
    for line in split_lines(text):
        line = line.strip()
        if not line:
            continue
        try:
            raw = json.loads(line)
            raw.pop("event_type", None)
            events.append(MemoryOperationEvent.model_validate(raw))
        except Exception:
            skipped += 1
    return events, skipped


def memory_trace_record(key: str, searched: list[list[MemoryOperationEvent]]) -> dict[str, Any]:
    """What ``nova memory trace -o json`` prints: *searched* holds each capsule's events."""
    edges = [edge for events in searched for edge in edges_for_events(events)]
    return {
        "memory_key": key,
        "writers": _dedupe(writers_of(edges, key)),
        "readers": _dedupe(readers_of(edges, key)),
        "capsules_searched": len(searched),
        "capsules_with_memory_operations": sum(1 for events in searched if events),
    }


def _load_events(capsule: Path) -> list[MemoryOperationEvent]:
    """Read memory operations from a capsule.

    A capsule with no memory facet is valid (ADR-0143 P1) — it yields an empty
    list, not an error. Malformed lines are skipped rather than aborting the
    query: a partially-written tail is the normal state of a capsule from a
    crashed run, which is exactly when a back-trace is most wanted.
    """
    try:
        text = read_required_capsule_text(capsule, MEMORY_EVENTS_FILE, operation="nova memory")
    except CapsuleRequiredFileError as exc:
        err_console.print(f"[red]error:[/red] {safe(exc)}")
        raise typer.Exit(code=2) from exc
    if text is None:
        return []
    events, skipped = events_of_text(text)
    if skipped:
        # stderr, not stdout: a warning interleaved into `-o json` output
        # makes the payload unparseable for the caller piping it.
        err_console.print(
            f"[yellow]warning:[/yellow] skipped {safe(skipped)} unreadable line(s) in "
            f"{safe(MEMORY_EVENTS_FILE)}",
            style="dim",
        )
    return events


def _require_capsule(capsule: Path, command: str) -> None:
    if not capsule.is_dir():
        console.print(f"[red]error:[/red] not a capsule directory: {safe(capsule)}")
        raise typer.Exit(code=2)
    require_readable_capsule(capsule, command, code=2, records=(MEMORY_EVENTS_FILE,))


def _dedupe(run_ids: list[str]) -> list[str]:
    """Drop repeats while preserving order.

    The same run's events can appear in more than one supplied capsule (a parent
    and its child, or the same capsule passed twice). Counting it twice would
    overstate a blast radius.
    """
    seen: set[str] = set()
    out: list[str] = []
    for run_id in run_ids:
        if run_id not in seen:
            seen.add(run_id)
            out.append(run_id)
    return out


@memory_app.command("lineage")
def memory_lineage(
    capsule: _CapsuleArg,
    output: _OutputArg = MemoryOutputFormat.text,
) -> None:
    """List the memory provenance edges implied by a capsule."""
    _require_capsule(capsule, "nova memory lineage")
    edges = edges_for_events(_load_events(capsule))

    if output is MemoryOutputFormat.json:
        emit_json(json.dumps([e.as_dict() for e in edges]))
        return

    if not edges:
        console.print(
            "No memory operations recorded in this capsule.", style="dim"
        )
        return

    table = Table(title=f"Memory lineage — {safe(capsule.name)}")
    table.add_column("edge_type")
    table.add_column("source")
    table.add_column("target")
    table.add_column("at")
    for edge in sorted(edges, key=lambda e: e.created_at):
        table.add_row(
            safe(edge.edge_type),
            safe(_describe(edge.source)),
            safe(_describe(edge.target)),
            safe(edge.created_at),
        )
    console.print(table)


def _describe(node: dict[str, Any]) -> str:
    if node.get("kind") == "memory":
        return f"memory:{node.get('memory_key')}"
    return f"run:{node.get('run_id')}"


@memory_app.command("trace")
def memory_trace(
    capsule: _CapsuleArg,
    key: _KeyArg,
    output: _OutputArg = MemoryOutputFormat.text,
    also: Annotated[
        list[Path] | None,
        typer.Option(
            "--also-capsule",
            help="Another capsule to search (repeatable). A blast radius spans runs.",
        ),
    ] = None,
) -> None:
    """Back-trace a memory key: which runs wrote it, and which read it.

    This is the poisoned-read query (NF-114): given a memory item implicated
    in a bad answer, `writers` is where the value came from and `readers` is
    the blast radius.

    A persistent memory store exists so one run can read what another wrote, so
    a single capsule cannot answer this: pass every capsule that might have
    touched the key with `--also-capsule`. The result always reports how many
    capsules were searched — a blast radius over 3 of 50 capsules is not the
    blast radius, and an answer whose coverage is unstated reads as complete.
    """
    # Coverage travels with the answer because a blast radius is only as wide as the
    # capsules searched: 3 of 50 read as all would be a wrong answer.
    found: list[list[MemoryOperationEvent]] = []
    for searched_capsule in [capsule, *(also or [])]:
        _require_capsule(searched_capsule, "nova memory trace")
        found.append(_load_events(searched_capsule))
    record = memory_trace_record(key, found)

    if output is MemoryOutputFormat.json:
        emit_json(json.dumps(record))
        return

    writers, readers = record["writers"], record["readers"]
    searched = record["capsules_searched"]
    console.print(f"[bold]memory:{safe(key)}[/bold]")
    if not writers and not readers:
        console.print(
            f"  no recorded operations on this key in the {safe(searched)} capsule(s) "
            "searched",
            style="dim",
        )
        return
    console.print(f"  written by ({len(writers)}), oldest first:")
    for run_id in writers or ["—"]:
        console.print(f"    {safe(run_id)}")
    console.print(f"  read by ({len(readers)}), oldest first:")
    for run_id in readers or ["—"]:
        console.print(f"    {safe(run_id)}")
    console.print(
        f"  searched {safe(searched)} capsule(s); "
        f"{safe(record['capsules_with_memory_operations'])} carried memory operations",
        style="dim",
    )
