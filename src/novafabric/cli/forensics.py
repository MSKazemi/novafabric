"""nova forensics — read-only DFIR views over an incident's evidence (ADR-0155).

This slice ships ``forensics timeline`` (D1): a deterministic, byte-identical-on-re-run view over
an incident's collected evidence. Future subcommands (``custody``, ``blast-radius`` — D2/D4) attach
here.

The command orders the event records of a JSON document as written; missing evidence is shown as
``gaps``, never raised (fail-open). With ``--capsule-root`` it also verifies the seal of every
capsule the records cite and lists each outcome; it never checks a record against a capsule's
contents. It prints references and states only.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console

from novafabric._oneline import printable
from novafabric.cli._markup import safe
from novafabric.cli._path_arg import require_local_path

forensics_app = typer.Typer(help="Read-only incident forensics over sealed evidence (ADR-0155).")
console = Console(emoji=False)
err_console = Console(emoji=False, stderr=True)


@forensics_app.command("timeline")
def timeline_cmd(
    evidence: Annotated[
        Path,
        typer.Argument(help="JSON: {incident_id, events:[{ts,source_capsule,seq,kind}], gaps?}."),
    ],
    json_out: Annotated[
        bool,
        typer.Option("--json", help="Emit the timeline as JSON."),
    ] = False,
    capsule_root: Annotated[
        Path | None,
        typer.Option(
            "--capsule-root",
            help=(
                "Verify the seal of every capsule the events cite, looked up by name in this "
                "directory (offline, from the capsule alone). Without it no capsule is checked."
            ),
        ),
    ] = None,
    require_verified: Annotated[
        bool,
        typer.Option(
            "--require-verified",
            help="Exit 1 unless every cited capsule verifies. Needs --capsule-root.",
        ),
    ] = False,
) -> None:
    """Render an incident's forensic timeline: a deterministic view over its event records.

    The records come from the evidence document as written. Pass --capsule-root to check the
    seal of every capsule they cite; a verified seal does not show the records match it.

    \b
    Examples:
      nova forensics timeline incident-evidence.json
      nova forensics timeline incident-evidence.json --json
      nova forensics timeline incident-evidence.json --capsule-root ~/.novafabric/capsules
    """
    require_local_path(capsule_root, "--capsule-root")
    from novafabric.forensics.source_check import (
        UNVERIFIED_STATUSES,
        check_sources,
        unverified_gaps,
    )
    from novafabric.forensics.timeline import TimelineEvent, merge_timeline

    if require_verified and capsule_root is None:
        err_console.print("[red]--require-verified needs --capsule-root.[/red]")
        raise typer.Exit(2)
    if capsule_root is not None and not capsule_root.is_dir():
        err_console.print(f"[red]Capsule root is not a directory:[/red] {safe(capsule_root)}")
        raise typer.Exit(2)

    if not evidence.exists():
        err_console.print(f"[red]Evidence document not found:[/red] {safe(evidence)}")
        raise typer.Exit(2)
    try:
        doc = json.loads(evidence.read_text())
    except (json.JSONDecodeError, OSError) as exc:
        err_console.print(f"[red]Could not read evidence document:[/red] {safe(exc)}")
        raise typer.Exit(2) from exc
    if not isinstance(doc, dict) or "incident_id" not in doc:
        err_console.print("[red]Document must be a JSON object with 'incident_id'.[/red]")
        raise typer.Exit(2)

    try:
        raw_events = doc.get("events", [])
        events = [
            rec if isinstance(rec, TimelineEvent) else TimelineEvent.model_validate(rec)
            for rec in raw_events
        ]
        gaps = list(doc.get("gaps", []))
        checks = None
        if capsule_root is not None:
            checks = check_sources((ev.source_capsule for ev in events), capsule_root)
            gaps.extend(unverified_gaps(checks))
        timeline = merge_timeline(
            str(doc["incident_id"]), events, gaps=gaps, source_checks=checks
        )
    except (KeyError, ValueError, TypeError) as exc:
        err_console.print(f"[red]Invalid evidence record:[/red] {safe(exc)}")
        raise typer.Exit(2) from exc
    unverified = [
        c for c in timeline.source_checks or () if c.status in UNVERIFIED_STATUSES
    ]
    exit_code = 1 if require_verified and unverified else 0

    if json_out:
        print(json.dumps(timeline.model_dump(mode="json"), indent=2))
        raise typer.Exit(exit_code)

    # Normative per NF-231-240: every exported artifact carries the line.
    console.print(f"[dim]{safe(timeline.honesty_line)}[/dim]")
    console.print(
        f"Forensic timeline: incident {safe(timeline.incident_id)}  "
        f"({len(timeline.events)} event(s), {len(timeline.gaps)} gap(s))"
    )
    for ev in timeline.events:
        detail = f"  {safe(ev.detail)}" if ev.detail else ""
        # kind rendered in parens, not "[...]", which rich would parse as markup and strip.
        source = f"{safe(ev.source_capsule)}#{ev.seq}"
        console.print(f"  {safe(ev.ts)}  {source}  ({safe(ev.kind)}){detail}")
    for gap in timeline.gaps:
        console.print(f"  [yellow]gap:[/yellow] {safe(gap)} (evidence not reconstructable)")
    if timeline.source_checks is None:
        console.print(
            "Source capsules: not checked (pass --capsule-root to verify each cited capsule)."
        )
    else:
        verified = len(timeline.source_checks) - len(unverified)
        console.print(
            f"Source capsules: {safe(verified)} of {len(timeline.source_checks)} verified."
        )
        for check in timeline.source_checks:
            detail = f"  {check.detail}" if check.detail else ""
            console.print(printable(f"  {check.capsule}: {check.status}{detail}"), markup=False)

    raise typer.Exit(exit_code)
