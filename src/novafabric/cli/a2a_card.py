"""nova a2a-card — portable A2A Agent Card evidence (ADR-0149 D1, NF-171).

``capture`` records a card as the ``a2a_card`` facet and writes the standalone
portable export. ``verify`` recomputes the fingerprint from a stored facet and
reports whether the card has been altered since capture.

``signature_ok`` is deliberately **not** asserted: A2A 1.0 cards are JWS-signed and
no JWS verifier is wired here, so the facet records ``signature_status:
"unverified: no JWS verifier configured"`` rather than reporting a verdict nobody
reached. ``verify`` exits ``1`` only on a *fingerprint* mismatch — the thing it can
actually prove.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Any

import typer
from rich.console import Console

from novafabric._json_depth import NestingTooDeepError, check_nesting, loads_bounded
from novafabric.a2a.card import (
    A2ACardError,
    build_facet,
    facet_from_capsule,
    verify_facet,
    write_portable_export,
)
from novafabric.cli._markup import safe as escape
from novafabric.cli._output import emit_json

app = typer.Typer(
    name="a2a-card",
    help="Portable A2A Agent Card evidence (experimental, ADR-0149 NF-171).",
    no_args_is_help=True,
)

console = Console(emoji=False)
err_console = Console(emoji=False, stderr=True)


#: A capsule holds the card at ``facets.a2a_card.card``: three levels around it.
_CARD_ENVELOPE_LEVELS = 3


def _load(path: Path, what: str, envelope_levels: int = 0) -> dict[str, Any]:
    if not path.is_file():
        err_console.print(f"[red]{what} not found:[/red] {escape(str(path))}", soft_wrap=True)
        raise typer.Exit(2)
    try:
        # The facet is written back indented, so the depth is bounded here.
        doc = loads_bounded(path.read_text(encoding="utf-8"), envelope_levels)
    # ValueError covers bad JSON, bad UTF-8 and an oversized integer.
    except (OSError, ValueError, RecursionError) as exc:
        err_console.print(f"[red]Could not read {what.lower()}:[/red] {escape(str(exc))}")
        raise typer.Exit(2) from exc
    if not isinstance(doc, dict):
        err_console.print(f"[red]{what} must be a JSON object.[/red]")
        raise typer.Exit(2)
    return doc


@app.command("capture")
def capture(
    card: Annotated[
        Path, typer.Option("--card", help="A2A Agent Card JSON document.")
    ],
    well_known_url: Annotated[
        str | None,
        typer.Option("--well-known-url", help="Where the card was served from."),
    ] = None,
    a2a_version: Annotated[
        str, typer.Option("--a2a-version", help="A2A protocol version.")
    ] = "1.0",
    outputs: Annotated[
        Path | None,
        typer.Option("--outputs", help="Write the portable export into this dir."),
    ] = None,
    out: Annotated[
        Path | None, typer.Option("--out", help="Write the facet JSON here.")
    ] = None,
) -> None:
    """Record an A2A Agent Card as portable capsule evidence."""
    doc = _load(card, "Card")
    try:
        facet = build_facet(doc, well_known_url=well_known_url, a2a_version=a2a_version)
    # ValueError: A2ACardError, or a string that cannot be encoded (lone surrogate).
    except ValueError as exc:
        err_console.print(f"[red]Cannot build the card facet:[/red] {escape(str(exc))}")
        raise typer.Exit(2) from exc

    if outputs is not None:
        written = write_portable_export(facet, outputs)
        # ``Path(".").name`` is empty: record the bare name, not "/<name>".
        facet = facet.model_copy(
            update={"portable_export": (Path(outputs.name) / written.name).as_posix()}
        )

    payload = facet.model_dump(exclude_none=True)
    if out is not None:
        out.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        console.print(
            f"[green]Captured[/green] {facet.card_fingerprint} -> {escape(str(out))}"
        )
    else:
        emit_json(json.dumps(payload))

    if facet.signature_ok is None:
        err_console.print(f"[yellow]signature:[/yellow] {facet.signature_status}")
    if facet.missing_fields:
        err_console.print(
            f"[yellow]card is missing:[/yellow] {', '.join(facet.missing_fields)}"
        )


@app.command("verify")
def verify(
    facet_file: Annotated[
        Path,
        typer.Option("--facet", help="A facet JSON, or a capsule carrying one."),
    ],
) -> None:
    """Recompute the card fingerprint and report whether the card changed."""
    doc = _load(facet_file, "Facet", _CARD_ENVELOPE_LEVELS)
    try:
        facet = facet_from_capsule(doc)
        if facet is None:
            from novafabric.a2a.card import A2ACardFacet

            facet = A2ACardFacet.model_validate(doc)
        check_nesting(facet.card)
        result = verify_facet(facet)
    except (A2ACardError, ValueError, NestingTooDeepError) as exc:
        err_console.print(f"[red]Invalid a2a_card facet:[/red] {escape(str(exc))}")
        raise typer.Exit(2) from exc

    emit_json(json.dumps(result.model_dump()))
    if result.signature_ok is None:
        err_console.print(f"[yellow]signature:[/yellow] {result.signature_status}")
    if result.signature_block_matches is False:
        err_console.print(
            "[red]signature block changed:[/red] the card's signature differs from the one captured"
        )
    if not result.fingerprint_matches or result.signature_block_matches is False:
        raise typer.Exit(1)
