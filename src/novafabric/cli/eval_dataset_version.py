"""nova eval dataset-version verify — walk a dataset-version chain (ADR-0154 D4 / NF-226).

Read-only and experimental. Verifies a chain document (a JSON array of
``{version, dataset_hash, split_hash, supersedes, effective_at, sig}`` entries): duplicate
versions (a split swap above all), the ``supersedes`` line, ``effective_at`` order, Ed25519
signatures when ``--public-key`` is given, and that ``--ref`` names exactly one entry.

Exit codes: 0 — verified (signatures checked, no finding); 2 — the document or key cannot be
read or is malformed; 3 — no finding, but signatures were not checked (no ``--public-key``), so
the chain is unverified; 4 — at least one finding (for example a split swap).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated

import typer

dataset_version_app = typer.Typer(
    help="Dataset-version chain integrity (ADR-0154 NF-226, experimental).",
    no_args_is_help=True,
)

#: Read caps: a chain document and a PEM public key are small files.
MAX_CHAIN_BYTES = 16 * 1024 * 1024
MAX_KEY_BYTES = 64 * 1024

EXIT_UNVERIFIED = 3
EXIT_FINDINGS = 4


def _read_bounded(path: Path, limit: int, what: str) -> bytes:
    if not path.is_file():
        typer.echo(f"Error: {what} not found: {path}", err=True)
        raise typer.Exit(2)
    try:
        with path.open("rb") as fh:
            data = fh.read(limit + 1)
    except OSError as exc:
        typer.echo(f"Error: could not read {what}: {exc.strerror or exc}", err=True)
        raise typer.Exit(2) from exc
    if len(data) > limit:
        typer.echo(f"Error: {what} is larger than {limit} bytes", err=True)
        raise typer.Exit(2)
    return data


@dataset_version_app.command("verify")
def dataset_version_verify_cmd(
    chain: Annotated[
        Path,
        typer.Argument(help="JSON array of dataset-version entries (append order)."),
    ],
    ref: Annotated[
        str | None,
        typer.Option("--ref", help="The version a score cites; must match exactly one entry."),
    ] = None,
    public_key: Annotated[
        Path | None,
        typer.Option(
            "--public-key",
            help="Ed25519 public key (PEM) the entries are signed with; without it "
            "signatures are not checked and the result is unverified (exit 3).",
        ),
    ] = None,
    json_out: Annotated[
        bool,
        typer.Option("--json", help="Emit the report as JSON."),
    ] = False,
) -> None:
    """Verify a dataset-version chain and flag a split swap.

    Exit 0 verified, 3 unverified (no --public-key), 4 a finding, 2 bad input.

    \b
    Examples:
      nova eval dataset-version verify chain.json --public-key signer.pub
      nova eval dataset-version verify chain.json --ref v3 --public-key signer.pub --json
    """
    from cryptography.exceptions import UnsupportedAlgorithm
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    from novafabric.eval.integrity.dataset_version import (
        ChainError,
        parse_chain,
        verify_chain,
    )

    raw = _read_bounded(chain, MAX_CHAIN_BYTES, "chain document")
    try:
        entries = parse_chain(raw)
    except ChainError as exc:
        typer.echo(f"Error: invalid chain document: {exc}", err=True)
        raise typer.Exit(2) from exc

    key: Ed25519PublicKey | None = None
    if public_key is not None:
        pem = _read_bounded(public_key, MAX_KEY_BYTES, "public key")
        try:
            loaded = serialization.load_pem_public_key(pem)
        except ValueError as exc:
            typer.echo("Error: --public-key is not a PEM public key", err=True)
            raise typer.Exit(2) from exc
        except UnsupportedAlgorithm as exc:
            # Not a ValueError: a PEM key of a type or curve the library does not
            # support escaped as a traceback (exit 1) instead of input error 2.
            typer.echo("Error: --public-key is not an Ed25519 key", err=True)
            raise typer.Exit(2) from exc
        if not isinstance(loaded, Ed25519PublicKey):
            typer.echo("Error: --public-key is not an Ed25519 key", err=True)
            raise typer.Exit(2)
        key = loaded

    report = verify_chain(entries, ref=ref, public_key=key)

    if json_out:
        typer.echo(json.dumps(report.model_dump(mode="json"), indent=2))
    else:
        typer.echo(f"Status: {report.status} ({report.entries} entries)")
        if report.head is not None:
            typer.echo(f"Head: {report.head}")
        if report.ref is not None and report.resolved_index is not None:
            later = (
                f", superseded by {report.superseded_by}" if report.superseded_by else ""
            )
            typer.echo(f"Ref {report.ref}: entry {report.resolved_index}{later}")
        if not report.signatures_checked:
            typer.echo("Signatures: not checked (pass --public-key)")
        for finding in report.findings:
            typer.echo(f"  {finding.code}: {finding.detail}")
        typer.echo(report.honesty_line)

    if report.status == "failed":
        raise typer.Exit(EXIT_FINDINGS)
    if report.status == "unverified":
        raise typer.Exit(EXIT_UNVERIFIED)
