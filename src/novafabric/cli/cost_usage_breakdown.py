"""nova cost usage-breakdown — token usage-type composition (ADR-0132 D3/D4).

Read-only. Loads a capsule directory, a capsule manifest or a bare ``usage_totals``
object and prints the
**composition** of its reported usage categories — each one's share of their sum, which is not a
distinct or billable token count because categories can overlap — plus the
`cached_tokens / input_tokens` ratio and factual `has_reasoning_tokens` / `is_multimodal` flags.
It reports **token composition only**: no cost/dollars (pricing is ADR-0133) and no
efficient/within-budget/verdict field. Honours the ADR-0132 "absent != zero" rule — a usage type
never reported is absent from the composition, never zero-filled.

This is the CLI half; it reads the ``usage_totals`` aggregate NovaFabric already writes to the
capsule manifest at finalize.

Exit codes: 0 — rendered; 2 — the input is missing or malformed.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated

import typer
import yaml
from rich.console import Console

from novafabric._capsule_manifest import (
    CapsuleManifestError,
    parse_manifest_bytes,
    read_capsule_manifest,
)
from novafabric.cli._markup import safe

console = Console(emoji=False)
err_console = Console(emoji=False, stderr=True)


def cost_usage_breakdown_cmd(
    document: Annotated[
        Path,
        typer.Argument(
            help=(
                "A capsule directory or manifest file (reads its `usage_totals`), "
                "or a JSON file holding a bare usage_totals object."
            )
        ),
    ],
    json_out: Annotated[
        bool,
        typer.Option("--json", help="Emit the breakdown as JSON."),
    ] = False,
) -> None:
    """Report the token usage-type composition of a capsule — descriptive only.

    Shares are of the sum of the reported categories. Categories can overlap
    (OpenAI counts cached and reasoning tokens inside input and output), so the
    sum is not a distinct or billable token count. A document that reports no
    category gives unknown (null with --json), not zero.

    \b
    Examples:
      nova cost usage-breakdown my-capsule
      nova cost usage-breakdown usage.json --json
    """
    from novafabric.cost.usage_breakdown import compute_usage_breakdown

    usage_totals = _usage_totals(document)
    if not isinstance(usage_totals, dict):
        err_console.print("[red]`usage_totals` must be an object.[/red]")
        raise typer.Exit(2)

    breakdown = compute_usage_breakdown(usage_totals)

    if json_out:
        print(json.dumps(breakdown.model_dump(mode="json"), indent=2))
        raise typer.Exit(0)

    if breakdown.counted_tokens is None:
        console.print(
            "Token usage breakdown: unknown. The document reports no token usage category, "
            "which does not mean that no tokens were used."
        )
        raise typer.Exit(0)

    console.print(
        f"Token usage breakdown (composition — not cost): "
        f"{safe(breakdown.counted_tokens)} summed over reported categories"
    )
    console.print(
        "Categories can overlap, so this is not a distinct or billable token count; "
        "each percentage is a share of that sum. Model calls that did not report a category "
        "are not in it."
    )
    for usage_type, share in breakdown.composition.items():
        console.print(f"  {safe(usage_type)}: {share * 100:.1f}%")
    if breakdown.cached_read_ratio is not None:
        console.print(
            f"  cached_tokens / input_tokens: {breakdown.cached_read_ratio * 100:.1f}%"
        )
    console.print(
        f"  reasoning: {safe(breakdown.has_reasoning_tokens)}  multimodal: "
        f"{safe(breakdown.is_multimodal)}"
    )

    raise typer.Exit(0)


def _usage_totals(document: Path) -> object:
    """The ``usage_totals`` value *document* names; exit 2 when it cannot be read.

    A capsule directory is read the way every other command reads it (the signed
    manifest when sealed). A manifest that records none gives an empty mapping,
    which is reported as unknown.
    """
    if not document.exists():
        err_console.print(f"[red]Document not found:[/red] {safe(document)}")
        raise typer.Exit(2)

    if document.is_dir():
        try:
            manifest = read_capsule_manifest(document, operation="cost usage-breakdown")
        except CapsuleManifestError as exc:
            err_console.print(f"[red]Could not read capsule:[/red] {safe(exc)}")
            raise typer.Exit(2) from exc
        if manifest is None:
            err_console.print(f"[red]Not a capsule (no manifest):[/red] {safe(document)}")
            raise typer.Exit(2)
        return manifest.data.get("usage_totals", {})

    is_yaml = document.suffix in (".yaml", ".yml")
    try:
        doc = parse_manifest_bytes(
            document.name if is_yaml else "document.json", document.read_bytes()
        )
    except (ValueError, yaml.YAMLError, OSError) as exc:
        err_console.print(f"[red]Could not read document:[/red] {safe(exc)}")
        raise typer.Exit(2) from exc
    if not isinstance(doc, dict):
        err_console.print("[red]Document must be a JSON or YAML object.[/red]")
        raise typer.Exit(2)

    if is_yaml:
        return doc.get("usage_totals", {})
    # A JSON manifest (with a `usage_totals` key) or a bare usage_totals object.
    return doc.get("usage_totals", doc)
