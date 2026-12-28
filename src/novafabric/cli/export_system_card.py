from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Optional

import typer
from rich.console import Console

from novafabric._paths import nova_home
from novafabric._safe_path import publish_bytes
from novafabric.cli._markup import safe
from novafabric.cli._sealed_output import refuse_default_output
from novafabric.compliance.system_card import SystemCardGenerator
from novafabric.evidence.signing import LocalSigner, generate_keypair

console = Console(emoji=False)


def _resolve_signer(key: Path | None) -> LocalSigner:
    """Load *key* if given, else create/load a local keypair under $NOVAFABRIC_HOME/keys."""
    if key is not None:
        return LocalSigner(key)
    keys_dir = nova_home() / "keys"
    priv_path = keys_dir / "ed25519.pem"
    if not priv_path.exists():
        generate_keypair(keys_dir)
    return LocalSigner(priv_path)


def _show_key_id(key: Path | None) -> None:
    """Print the id of the signing key. Creates nothing and never prints key material."""
    path = key if key is not None else nova_home() / "keys" / "ed25519.pem"
    try:
        signer = LocalSigner(path)
    except (OSError, ValueError) as exc:
        console.print(f"[red]✗[/red] failed to load signing key: {safe(exc)}", soft_wrap=True)
        raise typer.Exit(code=1) from exc
    typer.echo(signer.keyid)


def export_system_card_cmd(
    capsule_dir: Annotated[
        Optional[Path],
        typer.Argument(
            exists=True,
            file_okay=False,
            dir_okay=True,
            resolve_path=True,
            help="Path to a Run Capsule directory. Not used with --show-key-id.",
        ),
    ] = None,
    output: Annotated[
        Optional[Path],
        typer.Option(
            "--output",
            "-o",
            help="Path to write the sealed system-card DSSE envelope (JSON). "
            "Default: <capsule_dir>/system-card.intoto.json.",
        ),
    ] = None,
    key: Annotated[
        Optional[Path],
        typer.Option(
            "--key",
            exists=True,
            dir_okay=False,
            readable=True,
            help="PEM-encoded ed25519 private key to seal with. "
            "If omitted, a local key under $NOVAFABRIC_HOME/keys is created/used.",
        ),
    ] = None,
    show_key_id: Annotated[
        bool,
        typer.Option(
            "--show-key-id",
            help="Print the id of the signing key and exit; no card is built and no key "
            "is created.",
        ),
    ] = False,
) -> None:
    """Generate and SEAL an auto-generated system/audit card (ADR-0085).

    Assembles a card from capsule + eval + score + lineage facts and seals it with the
    existing DSSE/Ed25519 path. The card is generated, never hand-written, so it
    cannot drift from the capsule it describes. The sealed output verifies with
    the same verifier used for Evidence Bundles.

    Scope: single capsule.

    \b
    Examples:
      nova export-system-card path/to/my-capsule/
      nova export-system-card path/to/my-capsule/ -o card.intoto.json --key ed25519.pem
      nova export-system-card --show-key-id
    """
    if show_key_id:
        if capsule_dir is not None or output is not None:
            raise typer.BadParameter(
                "takes no capsule directory and no --output", param_hint="'--show-key-id'"
            )
        _show_key_id(key)
        return
    if capsule_dir is None:
        raise typer.BadParameter("missing argument", param_hint="'CAPSULE_DIR'")
    if not (capsule_dir / "capsule.yaml").exists():
        console.print(f"[red]✗[/red] Not a valid capsule directory: {safe(capsule_dir)}")
        raise typer.Exit(code=1)

    out_path = output or (capsule_dir / "system-card.intoto.json")
    if not output:  # a named --output is checked for every command
        refuse_default_output(capsule_dir, out_path.name)

    try:
        signer = _resolve_signer(key)
    except Exception as exc:
        console.print(f"[red]✗[/red] failed to load signing key: {safe(exc)}")
        raise typer.Exit(code=1) from exc

    gen = SystemCardGenerator()
    try:
        card = gen.build_card(capsule_dir)
        envelope = gen.seal_card(card, signer)
    except Exception as exc:
        console.print(f"[red]✗[/red] system-card generation failed: {safe(exc)}")
        raise typer.Exit(code=1) from exc

    data = json.dumps(envelope, indent=2, sort_keys=True).encode("utf-8")
    publish_bytes(out_path, data, chosen=output is not None)
    console.print(
        f"[green]✓[/green] sealed system-card written: {safe(out_path)} "
        f"(run_id={safe(card['run_id'])}, keyid={safe(signer.keyid)})"
    )
