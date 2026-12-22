"""``nova ledger`` — Adversary-Anchored Accountability Ledger (ADR-0094 A).

Three verbs:

- ``anchor`` — build per-stream sidecar chains for every ``.jsonl`` evidence
  stream, build + DSSE-sign a multi-stream checkpoint, and write a local
  finalize anchor (offline-safe).
- ``verify`` — verify the ledger and exit with the ADR-0094 taxonomy
  (0 ok / 3 tamper / 4 reorder / 5 truncation / 6 bad sig / 7 rollback /
  8 merkle / 9 anchor / 10 no checkpoint).
- ``status`` — show the per-stream chain heads.

Experimental, opt-in, additive: the ``.jsonl`` streams are never modified. This
module exposes ``ledger_app``; it is wired into the top-level CLI elsewhere.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Annotated, Optional

import typer
from rich.console import Console

from novafabric.capsule._manifest_write import sealed_capsule_containing
from novafabric.cli._markup import safe
from novafabric.compliance.export._seal_guard import StrictCoverageError, refuse_uncovered
from novafabric.evidence.signing import LocalSigner, verify_with_pem
from novafabric.trust.ledger._anchor import (
    SealedLedgerError,
    UnsignedAttestationLineError,
    anchor_capsule,
    discover_jsonl_streams,
)
from novafabric.trust.ledger._chain import (
    jsonl_path_for,
    verify_chain,
)
from novafabric.trust.ledger._checkpoint import checkpoint_path
from novafabric.trust.ledger._verify import (
    MERKLE_INCLUSION_LOG,
    MERKLE_INCLUSION_NONE,
    MERKLE_INCLUSION_SELF_CONSISTENT,
    exit_code_for,
    verify_ledger,
)

console = Console()

ledger_app = typer.Typer(
    help=(
        "Adversary-Anchored Accountability Ledger: per-stream sidecar chains + "
        "a forward-secure, externally anchored checkpoint (experimental, ADR-0094)."
    ),
    no_args_is_help=True,
)


def _resolve_capsule(ref: str) -> Path:
    candidate = Path(ref)
    if candidate.is_dir() and (candidate / "capsule.yaml").exists():
        return candidate
    console.print(f"[red]Not a valid capsule directory:[/red] {safe(ref)}")
    raise typer.Exit(code=1)


def _discover_jsonl_streams(capsule_dir: Path) -> list[str]:
    return discover_jsonl_streams(capsule_dir)


@ledger_app.command("anchor")
def ledger_anchor_cmd(
    capsule: Annotated[str, typer.Argument(help="Capsule directory")],
    key: Annotated[
        Path,
        typer.Option("--key", help="PEM ed25519 private key (DSSE-signs the checkpoint)"),
    ],
    node_id: Annotated[
        str, typer.Option("--node-id", help="Signing node identity")
    ] = "local",
    epoch: Annotated[
        int, typer.Option("--epoch", help="Ratchet epoch of the signing key")
    ] = 0,
    agent_id: Annotated[
        Optional[str], typer.Option("--agent-id", help="Agent identity to bind")
    ] = None,
    principal: Annotated[
        Optional[str], typer.Option("--principal", help="Principal (OIDC/RBAC subject)")
    ] = None,
    root_pubkey: Annotated[
        Optional[Path],
        typer.Option(
            "--root-pubkey",
            help=(
                "Operator-held root public key (PEM) the attestation lines are checked "
                "against. Without it the anchoring key is the root, which accepts a "
                "self-made chain."
            ),
        ),
    ] = None,
) -> None:
    """Build sidecar chains + sign a checkpoint for every ``.jsonl`` stream.

    Writes ``<capsule>/.ledger/<stream>.chain.json`` per stream and a signed
    ``<capsule>/.ledger/checkpoint.json`` with a local finalize anchor. The
    ``.jsonl`` evidence streams are never modified. On a sealed capsule
    ``.ledger/`` is not covered by the seal; one warning on stderr says so.

    Scores written after the capsule was sealed are in the score store
    ($NOVAFABRIC_HOME/scores), not in the capsule, and are not anchored.

    Scope: single capsule (local finalize, offline-safe).

    \b
    Examples:
      nova ledger anchor ./run --key ed25519.pem --node-id n1 --epoch 0
      nova ledger anchor ./run --key k.pem --agent-id a --principal alice@x
    """
    capsule_dir = _resolve_capsule(capsule)
    try:
        # A checkpoint is a signature over the capsule's streams; a broken seal exits 2.
        refuse_uncovered(capsule_dir, attesting=True)
    except StrictCoverageError as exc:
        console.print(f"[red]✗[/red] {safe(exc)}", soft_wrap=True)
        raise typer.Exit(code=1) from exc
    streams = _discover_jsonl_streams(capsule_dir)
    if not streams:
        console.print("[red]No .jsonl evidence streams to anchor.[/red]")
        raise typer.Exit(code=1)

    try:
        signer = LocalSigner(key)
    except (OSError, ValueError) as exc:
        console.print(f"[red]Failed to load signing key:[/red] {safe(exc)}")
        raise typer.Exit(code=1) from exc

    try:
        root_pem = root_pubkey.read_bytes() if root_pubkey is not None else None
    except OSError as exc:
        console.print(f"[red]Failed to read --root-pubkey:[/red] {safe(exc)}")
        raise typer.Exit(code=1) from exc

    try:
        record = anchor_capsule(
            capsule_dir,
            signer,
            node_id=node_id,
            epoch=epoch,
            agent_id=agent_id,
            principal=principal,
            root_public_pem=root_pem,
        )
    except (SealedLedgerError, UnsignedAttestationLineError, ValueError) as exc:
        console.print(f"[red]✗[/red] {safe(exc)}", soft_wrap=True)
        raise typer.Exit(code=1) from exc
    path = checkpoint_path(capsule_dir)

    console.print(
        f"[green]✓[/green] Anchored {len(streams)} stream(s); "
        f"checkpoint {safe(record.checkpoint_id)} → {safe(path)}"
    )
    if sealed_capsule_containing(capsule_dir) is not None:
        typer.echo(
            "warning: .ledger/ is not covered by the seal; "
            "nova verify --strict will report it",
            err=True,
        )


@ledger_app.command("verify")
def ledger_verify_cmd(
    capsule: Annotated[str, typer.Argument(help="Capsule directory")],
    pubkey: Annotated[
        Optional[Path],
        typer.Option("--pubkey", help="PEM ed25519 public key to verify the checkpoint"),
    ] = None,
    observed_epoch: Annotated[
        Optional[int],
        typer.Option("--observed-epoch", help="Reject a checkpoint epoch below this"),
    ] = None,
    merkle_db: Annotated[
        Optional[str],
        typer.Option(
            "--merkle-db",
            help=(
                "The NovaSeal Merkle log the checkpoint was appended to (SQLite path or "
                "Postgres DSN; opened read-only in effect, never created). Checks "
                "inclusion against that log: its leaves must hold the checkpoint at "
                "log_index and reproduce the recorded tree head; a checkpoint without a "
                "merkle block must be in the log. Failure exits 8."
            ),
        ),
    ] = None,
) -> None:
    """Verify the ledger; exit with the ADR-0094 taxonomy.

    Without ``--pubkey`` the check is structural (chains + epoch + Merkle +
    anchor); the signature is then not verified. Exit 8 applies only to a
    checkpoint carrying a merkle block (appended to a NovaSeal log through the
    Python API), or to any checkpoint when ``--merkle-db`` is given; checkpoints
    written by nova ledger anchor carry none.

    What exit 0 proves about Merkle inclusion: without ``--merkle-db``, only that
    the checkpoint's merkle block is self-consistent (its leaf is this checkpoint
    and its proof recomputes its root). The block is outside the checkpoint
    signature, so a fabricated tree that no log ever held — or a removed block —
    also passes. With ``--merkle-db``, that the supplied log holds the checkpoint
    and reproduces the recorded tree head from its own leaves.

    \b
    Exit codes: 0 ok | 3 tamper | 4 reorder | 5 truncation | 6 bad sig |
                7 rollback | 8 merkle | 9 anchor | 10 no checkpoint

    \b
    Examples:
      nova ledger verify ./run --pubkey ed25519.pub.pem
      nova ledger verify ./run --pubkey k.pub --observed-epoch 5
      nova ledger verify ./run --pubkey k.pub --merkle-db ~/.novafabric/novaseal-merkle.db
    """
    capsule_dir = _resolve_capsule(capsule)
    merkle_log = None
    if merkle_db is not None:
        from novafabric.trust.novaseal.log_location import is_postgres_dsn  # noqa: PLC0415
        from novafabric.trust.novaseal.merkle import (  # noqa: PLC0415
            MerkleError,
            open_existing_merkle_log,
        )

        try:
            # Verification never writes the log: no migration, no side file (ADR-0297 S2).
            merkle_log = open_existing_merkle_log(
                merkle_db, read_only=not is_postgres_dsn(str(merkle_db))
            )
        except (MerkleError, sqlite3.DatabaseError) as exc:
            console.print(f"[red]Merkle log cannot be read:[/red] {safe(exc)}")
            raise typer.Exit(code=2) from exc
        if merkle_log is None:
            console.print(f"[red]Merkle log not found:[/red] {safe(merkle_db)}")
            raise typer.Exit(code=2)

    verify_fn = None
    if pubkey is not None:
        try:
            pub_pem = pubkey.read_bytes()
        except OSError as exc:
            console.print(f"[red]Failed to read public key:[/red] {safe(exc)}")
            raise typer.Exit(code=1) from exc

        def verify_fn(pae: bytes, sig: bytes) -> bool:
            return verify_with_pem(pub_pem, pae, sig)

    try:
        verdict = verify_ledger(
            capsule_dir, None, verify_fn, observed_epoch=observed_epoch, merkle_log=merkle_log
        )
    finally:
        if merkle_log is not None:
            merkle_log.close()
    code = exit_code_for(verdict)
    if verdict.ok and verify_fn is not None:
        console.print("[green]✓ ledger OK[/green]")
        console.print("  checkpoint signature verified (--pubkey)")
        console.print(f"  {_MERKLE_INCLUSION_LINES[verdict.merkle_inclusion]}")
    elif verdict.ok:
        # Review trust-evidence-10: without the key the check is structural, and a
        # ledger edited then re-anchored with ANY key passes it. Never print an
        # unqualified OK for that; exit 0 stays (the documented structural meaning).
        console.print("[yellow]✓ ledger structure consistent — signature NOT VERIFIED[/yellow]")
        console.print(
            "  no --pubkey: chains, epoch and anchor are self-consistent, but an edited "
            "ledger re-anchored with any key also passes; verify with the signer's key"
        )
        console.print(f"  {_MERKLE_INCLUSION_LINES[verdict.merkle_inclusion]}")
    else:
        console.print(f"[red]✗ {verdict.exit.name}[/red] (exit {code})")
        for reason in verdict.reasons:
            console.print(f"  - {safe(reason)}")
    raise typer.Exit(code=code)


_MERKLE_INCLUSION_LINES = {
    MERKLE_INCLUSION_LOG: "Merkle inclusion: checked against the Merkle log (--merkle-db)",
    MERKLE_INCLUSION_SELF_CONSISTENT: (
        "Merkle inclusion: merkle block self-consistent only — it is unsigned and was "
        "not compared with any log; pass --merkle-db to check inclusion"
    ),
    MERKLE_INCLUSION_NONE: "Merkle inclusion: no claim (no merkle block)",
}


@ledger_app.command("status")
def ledger_status_cmd(
    capsule: Annotated[str, typer.Argument(help="Capsule directory")],
    fmt: Annotated[
        str, typer.Option("--format", help="Output format: table | json")
    ] = "table",
) -> None:
    """Show per-stream sidecar-chain heads (chain health).

    \b
    Examples:
      nova ledger status ./run
      nova ledger status ./run --format json
    """
    capsule_dir = _resolve_capsule(capsule)
    streams = _discover_jsonl_streams(capsule_dir)
    rows: list[dict[str, object]] = []
    for stream in streams:
        chain = capsule_dir / ".ledger" / f"{stream}.chain.json"
        if not chain.exists():
            continue
        verdict = verify_chain(capsule_dir, stream)
        rows.append(
            {
                "stream": stream,
                "seq_high": verdict.seq_high,
                "record_count": verdict.record_count,
                "head_link_hash": "sha256:" + verdict.head_link_hash
                if verdict.head_link_hash
                else "",
                "status": verdict.tamper_class.value,
                "jsonl_present": jsonl_path_for(capsule_dir, stream).exists(),
            }
        )

    if not rows:
        console.print("[red]No sidecar chains found (run `nova ledger anchor`).[/red]")
        raise typer.Exit(code=1)

    if fmt == "json":
        typer.echo(json.dumps({"streams": rows}, indent=2))
        return

    for row in rows:
        console.print(
            f"{safe(row['stream']):<18} seq_high={row['seq_high']:<4} "
            f"records={row['record_count']:<4} status={row['status']}"
        )
