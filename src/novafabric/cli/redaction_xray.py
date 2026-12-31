"""nova redaction-xray — project a capsule's redaction / secret-scan state.

ADR-0174 (data slice), read-only. Loads a JSON document describing a capsule's field-protection
state and prints a per-field state overlay + a coverage meter + per-state counts. This is the
CLI/JSON half of feature F-06; the `ui/dashboard/` heat-overlay tree is future design.

Input is a JSON object with EITHER:
  {"fields":   [{"path": ..., "state": "clear|redacted|secret_scrubbed|never_captured|unknown"}]}
  {"findings": [ raw MaskingPipeline finding records ]}   # or a redaction-proof.json

A findings document may also carry ``masker_findings`` and ``masker_errors`` (ADR-0135);
a field named by an error is ``unknown`` and listed as a masking failure.

**No field value is ever printed** — the command surfaces field paths and states only
(ADR-0174 §1). Any value handed in alongside a record is dropped by the projection.

Exit codes: 0 — report rendered; 2 — input missing or malformed.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Optional

import typer
from rich.console import Console

from novafabric._capsule_fs import CapsuleRequiredFileError, read_required_capsule_member
from novafabric.cli._markup import safe as escape

console = Console(emoji=False)
err_console = Console(emoji=False, stderr=True)

_MARK = {
    "clear": "[dim]·[/dim]",
    "redacted": "[yellow]▨[/yellow]",
    "secret_scrubbed": "[red]■[/red]",
    "never_captured": "[dim]░[/dim]",
    "unknown": "[magenta]?[/magenta]",
}


def redaction_xray_cmd(
    document: Annotated[
        Optional[Path],
        typer.Argument(
            help="JSON with 'fields' (path+state) or raw 'findings'. "
            "Omit when using --capsule."
        ),
    ] = None,
    capsule: Annotated[
        Optional[Path],
        typer.Option(
            "--capsule",
            help="Capsule directory to read redaction-proof.json from, instead of "
            "supplying a document by hand.",
            exists=True,
            file_okay=False,
        ),
    ] = None,
    capsule_id: Annotated[
        str | None,
        typer.Option(
            "--capsule-id",
            help="Label the report with this capsule id. NOTE: a label only — it "
            "selects nothing. Use --capsule to read from a capsule.",
        ),
    ] = None,
    json_out: Annotated[
        bool,
        typer.Option("--json", help="Emit the X-Ray report as JSON."),
    ] = False,
) -> None:
    """Render a Redaction / Secret-scan X-Ray from a capsule's protection metadata.

    \b
    Examples:
      nova redaction-xray --capsule .novafabric/runs/01HX.../
      nova redaction-xray xray.json
      nova redaction-xray xray.json --json --capsule-id run-42
    """
    from novafabric.masking.xray import (
        build_field_xray,
        build_proof_xray,
        uncovered_proof_xray,
    )
    from novafabric.trust.novaseal.capsule_verify import redaction_proof_not_covered

    report = None

    if capsule is not None:
        if document is not None:
            err_console.print(
                "[red]Pass either a document or --capsule, not both.[/red]"
            )
            raise typer.Exit(2)
        proof = capsule / "redaction-proof.json"
        if not proof.exists():
            err_console.print(
                f"[red]No redaction-proof.json in {escape(capsule)}[/red] — the capsule was "
                "captured without the masking pipeline, so there is no protection "
                "metadata to X-Ray."
            )
            raise typer.Exit(2)
        # A proof the seal does not cover is not read: it may say anything.
        if redaction_proof_not_covered(capsule):
            report = uncovered_proof_xray(capsule_id or capsule.name)
        else:
            try:
                capsule_text = (
                    read_required_capsule_member(proof, operation="nova redaction-xray") or ""
                )
                doc = json.loads(capsule_text)
            except (json.JSONDecodeError, OSError, CapsuleRequiredFileError) as exc:
                err_console.print(f"[red]Could not read redaction proof:[/red] {escape(exc)}")
                raise typer.Exit(2) from exc
            if not isinstance(doc, dict):
                err_console.print("[red]The redaction proof is not a JSON object.[/red]")
                raise typer.Exit(2)
            # Read the authoritative id from the proof BEFORE narrowing `doc` —
            # the directory name is only a fallback for a proof that omits it.
            capsule_id = capsule_id or str(doc.get("capsule_run_id") or capsule.name)
            # A capsule with zero findings is a real, meaningful result (nothing
            # sensitive was found) — not an error and not an empty document.
            doc.setdefault("findings", [])
            document = None
    elif document is None:
        err_console.print(
            "[red]Provide a document path or --capsule <dir>.[/red]"
        )
        raise typer.Exit(2)

    if report is None:
        if document is not None and not document.exists():
            err_console.print(f"[red]X-Ray document not found:[/red] {escape(document)}")
            raise typer.Exit(2)
        if document is not None:
            try:
                doc = json.loads(document.read_text())
            except (json.JSONDecodeError, OSError) as exc:
                err_console.print(f"[red]Could not read document:[/red] {escape(exc)}")
                raise typer.Exit(2) from exc
        if not isinstance(doc, dict) or not ("fields" in doc or "findings" in doc):
            err_console.print(
                "[red]Document must be a JSON object with 'fields' or 'findings'.[/red]"
            )
            raise typer.Exit(2)

        try:
            if "findings" in doc:
                report = build_proof_xray(doc, capsule_id=capsule_id)
            else:
                report = build_field_xray(doc["fields"], capsule_id=capsule_id)
        except (KeyError, ValueError, TypeError) as exc:
            err_console.print(f"[red]Invalid field/finding record:[/red] {escape(exc)}")
            raise typer.Exit(2) from exc

    if json_out:
        # model_dump carries path+state only — values can never be present here.
        print(json.dumps(report.model_dump(mode="json"), indent=2))
        raise typer.Exit(0)

    cov = "n/a" if report.coverage is None else f"{report.coverage * 100:.0f}%"
    header = f"Redaction X-Ray: coverage {cov} of sensitive surface"
    if report.capsule_id:
        header += f"   capsule: {report.capsule_id}"
    console.print(header)
    console.print(
        "  counts: " + "  ".join(f"{k}={v}" for k, v in report.counts.items())
    )
    if report.masking_failures:
        console.print(
            f"  [red]masking FAILED on {len(report.masking_failures)} field(s) — "
            "not verified as clean:[/red]"
        )
        for failure in report.masking_failures:
            console.print(
                f"  [red]x[/red] {escape(failure.path)}  "
                f"(reason: {escape(failure.reason)}; action: {escape(failure.action_taken)})",
                soft_wrap=True,
            )
    for field in report.fields:
        console.print(
            f"  {_MARK.get(field.state.value, '?')} {escape(field.path)}  "
            f"({escape(field.state.value)})",
            soft_wrap=True,
        )

    raise typer.Exit(0)
