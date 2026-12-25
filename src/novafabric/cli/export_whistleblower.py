"""nova export-whistleblower — source-protecting attestation over a sealed bundle (ADR-0169/NF-375).

Read-only. Loads a bundle's ``content_digest`` and ``authenticity_attestation`` (a reference to the
bundle's existing Evidence-Bundle Ed25519 signature — this slice never signs) plus an optional
``anonymity_set_ref``, and renders a source-protecting statement. Both values are copied **as
given**: no bundle is opened and no signature is checked (``nova verify <bundle>.zip`` does), so
the statement is operator-asserted (ADR-0197). Authenticity can be proven from the referenced
signature **without revealing the source**.

Source protection is a **hard invariant** (I-5): if the input carries any field matching a
source-identity / contact / routing shape (a ``submitter_email``, an ``ip_address``, …) the export
**refuses** and exits non-zero — it never silently carries such a field.

Exit codes: 0 — rendered; 2 — the input is missing/malformed, or it carries a source-identifying
field.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console

from novafabric.cli._markup import safe

console = Console(emoji=False)
err_console = Console(emoji=False, stderr=True)


def export_whistleblower_cmd(
    document: Annotated[
        Path,
        typer.Argument(
            help="JSON: {content_digest, authenticity_attestation, anonymity_set_ref?}."
        ),
    ],
    json_out: Annotated[
        bool,
        typer.Option("--json", help="Emit the attestation as JSON."),
    ] = False,
) -> None:
    """Render a source-protecting whistleblower attestation over a sealed bundle.

    \b
    Examples:
      nova export-whistleblower wb.json
      nova export-whistleblower wb.json --json
    """
    from novafabric.compliance.export.public._whistleblower import (
        attestation_document,
        build_whistleblower_attestation,
    )

    if not document.exists():
        err_console.print(f"[red]Document not found:[/red] {safe(document)}")
        raise typer.Exit(2)
    try:
        doc = json.loads(document.read_text(encoding="utf-8"))
    except UnicodeDecodeError as exc:
        err_console.print(f"[red]Could not read document:[/red] {safe(document)} is not UTF-8 text")
        raise typer.Exit(2) from exc
    except (json.JSONDecodeError, OSError) as exc:
        err_console.print(f"[red]Could not read document:[/red] {safe(exc)}")
        raise typer.Exit(2) from exc
    if not isinstance(doc, dict):
        err_console.print("[red]Document must be a JSON object.[/red]")
        raise typer.Exit(2)

    try:
        attestation = build_whistleblower_attestation(doc)
    except (ValueError, TypeError) as exc:
        # Includes the source-protection refusal — surface it plainly (exit 2).
        err_console.print(f"[red]Refused:[/red] {safe(exc)}")
        raise typer.Exit(2) from exc

    if json_out:
        print(json.dumps(attestation_document(attestation), indent=2))
        raise typer.Exit(0)

    console.print(
        "Whistleblower attestation (source-protecting; operator-asserted — the digest and "
        "signature reference are copied as given, not verified)",
        soft_wrap=True,
    )
    console.print(f"  content_digest:           {safe(attestation.content_digest)}")
    console.print(f"  authenticity_attestation: {safe(attestation.authenticity_attestation)}")
    console.print(f"  anonymity_set_ref:        {safe(attestation.anonymity_set_ref)}")

    raise typer.Exit(0)
