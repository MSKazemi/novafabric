"""``nova ledger`` — Adversary-Anchored Accountability Ledger (ADR-0094 A).

Three verbs:

- ``anchor`` — build per-stream sidecar chains for every ``.jsonl`` evidence
  stream, build + DSSE-sign a multi-stream checkpoint, and write a local
  finalize anchor (offline-safe).
- ``verify`` — verify the ledger and exit with the ADR-0094 taxonomy
  (0 ok / 3 tamper / 4 reorder / 5 truncation / 6 bad sig / 7 rollback /
  8 merkle / 9 anchor / 10 no checkpoint).
- ``status`` — show the per-stream chain heads.

Experimental, opt-in, additive: the ``.jsonl`` streams are never modified, except
that ``anchor --rotate-from`` appends one key-rotation line to
``attestations.jsonl``. This module exposes ``ledger_app``; it is wired into the
top-level CLI elsewhere.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Annotated, Optional

import typer
from rich.console import Console

from novafabric._bounded_read import read_regular_bytes
from novafabric._capsule_fs import CapsuleEntryError
from novafabric._oneline import visible_verdict
from novafabric._paths import EVIDENCE_KEY_NAME, nova_home
from novafabric.capsule._manifest_write import sealed_capsule_containing
from novafabric.cli._markup import safe
from novafabric.cli._path_arg import require_choice
from novafabric.compliance.export._seal_guard import StrictCoverageError, refuse_uncovered
from novafabric.evidence.signing import LocalSigner, verify_with_pem
from novafabric.trust.ledger._anchor import (
    NotCurrentKeyError,
    anchor_capsule,
    attestation_stream_bytes,
    discover_jsonl_streams,
    require_not_rotated_away,
    require_public_key,
    rotate_key,
)
from novafabric.trust.ledger._chain import (
    jsonl_path_for,
    verify_chain,
)
from novafabric.trust.ledger._checkpoint import checkpoint_path
from novafabric.trust.ledger._report import verification_record
from novafabric.trust.ledger._verify import (
    MERKLE_INCLUSION_LOG,
    MERKLE_INCLUSION_NONE,
    MERKLE_INCLUSION_SELF_CONSISTENT,
    exit_code_for,
    unanchored_note,
    verify_ledger,
)

console = Console(emoji=False)
# Errors go to stderr, so that ``--json`` output on stdout stays parseable.
err_console = Console(emoji=False, stderr=True)

_SIGNING_KEY = "signing key"

ledger_app = typer.Typer(
    help=(
        "Adversary-Anchored Accountability Ledger: per-stream sidecar chains + "
        "a signed checkpoint (experimental, ADR-0094)."
    ),
    no_args_is_help=True,
)


def _resolve_capsule(ref: str) -> Path:
    candidate = Path(ref)
    if candidate.is_dir() and (candidate / "capsule.yaml").exists():
        return candidate
    err_console.print(f"[red]Not a valid capsule directory:[/red] {safe(ref)}")
    raise typer.Exit(code=1)


def _discover_jsonl_streams(capsule_dir: Path) -> list[str]:
    return discover_jsonl_streams(capsule_dir)


def _load_signer(path: Path, what: str) -> LocalSigner:
    try:
        return LocalSigner(path)
    except (OSError, ValueError) as exc:
        err_console.print(f"[red]Failed to load {safe(what)}:[/red] {safe(exc)}", soft_wrap=True)
        if isinstance(exc, FileNotFoundError) and what == _SIGNING_KEY:
            made = nova_home() / "keys" / EVIDENCE_KEY_NAME
            err_console.print(
                f"`nova init` creates a signing key at {safe(made)}; pass it with --key.",
                soft_wrap=True,
            )
        raise typer.Exit(code=1) from exc


def _read_public_key(path: Path, what: str) -> bytes:
    try:
        pem = read_regular_bytes(path)
        require_public_key(pem, what)
    except (OSError, ValueError) as exc:
        err_console.print(f"[red]Failed to read {safe(what)}:[/red] {safe(exc)}", soft_wrap=True)
        raise typer.Exit(code=1) from exc
    return pem


def _advise_after_rotation(cause: Exception) -> None:
    err_console.print(
        "The rotation line is recorded. Fix what stopped the anchor "
        f"({safe(cause)}), then run the same command again.",
        soft_wrap=True,
    )


@ledger_app.command("anchor")
def ledger_anchor_cmd(
    capsule: Annotated[str, typer.Argument(help="Capsule directory")],
    key: Annotated[
        Path,
        typer.Option(
            "--key",
            help=(
                "PEM ed25519 private key (DSSE-signs the checkpoint); `nova init` creates "
                "one at $NOVAFABRIC_HOME/keys/signing_key.pem"
            ),
        ),
    ],
    node_id: Annotated[
        str, typer.Option("--node-id", help="Signing node identity")
    ] = "local",
    epoch: Annotated[
        int, typer.Option("--epoch", min=0, help="Ratchet epoch of the signing key")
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
                "against; --key must then be the current key. Without it the anchoring "
                "key is the root, which accepts a self-made chain. Required with "
                "--rotate-from."
            ),
        ),
    ] = None,
    rotate_from: Annotated[
        Optional[Path],
        typer.Option(
            "--rotate-from",
            help=(
                "Rotate this capsule's ledger key: the PEM ed25519 private key that is "
                "current now. It signs a rotation line, then --key anchors. Needs "
                "--root-pubkey, the ledger's first public key."
            ),
        ),
    ] = None,
) -> None:
    """Build sidecar chains + sign a checkpoint for every ``.jsonl`` stream.

    Writes ``<capsule>/.ledger/<stream>.chain.json`` per stream and a signed
    ``<capsule>/.ledger/checkpoint.json`` with a local finalize anchor. The
    ``.jsonl`` evidence streams are never modified, except that ``--rotate-from``
    appends one line to ``attestations.jsonl``. On a sealed capsule
    ``.ledger/`` is not covered by the seal; one warning on stderr says so.
    Under a legal hold or WORM lock a ledger that is there is not replaced.

    Key rotation is per capsule and is not revocation: whoever holds the old key
    can remove the rotation and everything after it, and a copy of the capsule
    from before the rotation can be put back. ``verify --root-pubkey`` alone
    catches neither; adding ``--pubkey <new public key>`` does. The keys are
    static PEM files, so there is no forward security.

    Scores written after the capsule was sealed are in the score store
    ($NOVAFABRIC_HOME/scores), not in the capsule, and are not anchored.

    Scope: single capsule (local finalize, offline-safe).

    \b
    Examples:
      nova ledger anchor ./run --key ed25519.pem --node-id n1 --epoch 0
      nova ledger anchor ./run --key k.pem --agent-id a --principal alice@x
      nova ledger anchor ./run --key new.pem --rotate-from old.pem --root-pubkey first.pub
    """
    capsule_dir = _resolve_capsule(capsule)
    if rotate_from is not None and root_pubkey is None:
        # Without it a wrong --rotate-from key is accepted on a capsule with no lines.
        err_console.print(
            "[red]✗[/red] --rotate-from needs --root-pubkey: the first public key of this "
            "capsule's ledger, kept outside the capsule. Nothing was written.",
            soft_wrap=True,
        )
        raise typer.Exit(code=1)
    try:
        # A checkpoint is a signature over the capsule's streams; a broken seal exits 2.
        refuse_uncovered(capsule_dir, attesting=True)
    except StrictCoverageError as exc:
        err_console.print(f"[red]✗[/red] {safe(exc)}", soft_wrap=True)
        raise typer.Exit(code=1) from exc
    streams = _discover_jsonl_streams(capsule_dir)
    if not streams:
        err_console.print("[red]No .jsonl evidence streams to anchor.[/red]")
        raise typer.Exit(code=1)

    signer = _load_signer(key, _SIGNING_KEY)
    outgoing = None
    if rotate_from is not None:
        outgoing = _load_signer(rotate_from, "--rotate-from key")

    try:
        root_pem = read_regular_bytes(root_pubkey) if root_pubkey is not None else None
    except OSError as exc:
        err_console.print(f"[red]Failed to read --root-pubkey:[/red] {safe(exc)}")
        raise typer.Exit(code=1) from exc

    rotated: bool | None = None
    try:
        if outgoing is not None and root_pem is not None:  # refused above without a root
            rotated = rotate_key(
                capsule_dir, outgoing, signer.public_pem, root_public_pem=root_pem
            )
            if rotated:
                console.print(
                    f"[green]✓[/green] Rotation line appended: keyid {safe(outgoing.keyid)} "
                    f"→ {safe(signer.keyid)}",
                    soft_wrap=True,
                )
            else:
                console.print("[green]✓[/green] Rotation already recorded")
        record = anchor_capsule(
            capsule_dir,
            signer,
            node_id=node_id,
            epoch=epoch,
            agent_id=agent_id,
            principal=principal,
            root_public_pem=root_pem,
        )
    except (OSError, ValueError) as exc:  # sealed or unwritable files, a line, a key
        err_console.print(f"[red]✗[/red] {safe(exc)}", soft_wrap=True)
        if rotated:
            _advise_after_rotation(exc)
        raise typer.Exit(code=1) from exc
    except CapsuleEntryError as exc:  # the root command prints it and sets the exit code
        if rotated:
            _advise_after_rotation(exc)
        raise
    path = checkpoint_path(capsule_dir)
    if root_pem is None:
        try:
            require_not_rotated_away(attestation_stream_bytes(capsule_dir), signer.public_pem)
        except NotCurrentKeyError:
            typer.echo(
                "warning: attestations.jsonl rotates away from this --key; without "
                "--root-pubkey a retired key is not refused, and nova ledger verify "
                "--root-pubkey fails this checkpoint",
                err=True,
            )

    console.print(
        f"[green]✓[/green] Anchored {len(streams)} stream(s); "
        f"checkpoint {safe(record.checkpoint_id)} → {safe(path)}"
    )
    if sealed_capsule_containing(capsule_dir) is not None:
        typer.echo(
            "warning: .ledger/ is not covered by the seal; "
            "nova verify --strict will report it"
            if outgoing is None
            else "warning: attestations.jsonl and .ledger/ are not covered by the seal; "
            "nova verify --strict will report them",
            err=True,
        )


@ledger_app.command("verify")
def ledger_verify_cmd(
    capsule: Annotated[str, typer.Argument(help="Capsule directory")],
    pubkey: Annotated[
        Optional[Path],
        typer.Option(
            "--pubkey",
            help=(
                "PEM ed25519 public key to verify the checkpoint. With --root-pubkey: "
                "the key that must be the current one."
            ),
        ),
    ] = None,
    root_pubkey: Annotated[
        Optional[Path],
        typer.Option(
            "--root-pubkey",
            help=(
                "Operator-held root public key (PEM) of a ledger whose key may have been "
                "rotated: checks the attestation lines and verifies the checkpoint with "
                "the current key. Alone it does not detect a rotation the old key removed, "
                "or a copy of the capsule from before a rotation."
            ),
        ),
    ] = None,
    observed_epoch: Annotated[
        Optional[int],
        typer.Option("--observed-epoch", min=0, help="Reject a checkpoint epoch below this"),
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
    as_json: Annotated[
        bool, typer.Option("--json", help="Print the verdict as JSON.")
    ] = False,
) -> None:
    """Verify the ledger; exit with the ADR-0094 taxonomy.

    Without ``--pubkey`` or ``--root-pubkey`` the check is structural (chains +
    epoch + Merkle + anchor); the signature is then not verified.

    With ``--root-pubkey`` the ``attestations.jsonl`` lines are checked (exit 3)
    and the checkpoint must be signed by the key the rotations lead to (exit 6).
    Whoever holds an earlier key can remove a rotation and all that followed, or
    put back a copy from before it, and the root alone then passes: add
    ``--pubkey`` with the newest public key to require it. There is no
    revocation, and static PEM keys give no forward security.

    Exit 8 applies only to a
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
      nova ledger verify ./run --root-pubkey first.pub --pubkey current.pub
      nova ledger verify ./run --pubkey k.pub --observed-epoch 5
      nova ledger verify ./run --pubkey k.pub --merkle-db ~/.novafabric/novaseal-merkle.db
    """
    capsule_dir = _resolve_capsule(capsule)
    merkle_log = None
    if merkle_db is not None:
        from novafabric.trust.novaseal.log_location import (  # noqa: PLC0415
            is_postgres_dsn,
            shown_location,
        )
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
            err_console.print(f"[red]Merkle log cannot be read:[/red] {safe(exc)}")
            raise typer.Exit(code=2) from exc
        if merkle_log is None:
            err_console.print(f"[red]Merkle log not found:[/red] {safe(shown_location(merkle_db))}")
            raise typer.Exit(code=2)

    verify_fn = None
    root_pem = pinned_pem = None
    if root_pubkey is not None:
        root_pem = _read_public_key(root_pubkey, "--root-pubkey")
        if pubkey is not None:
            pinned_pem = _read_public_key(pubkey, "--pubkey")
    elif pubkey is not None:
        try:
            pub_pem = read_regular_bytes(pubkey)
        except OSError as exc:
            err_console.print(f"[red]Failed to read public key:[/red] {safe(exc)}")
            raise typer.Exit(code=1) from exc

        def verify_fn(pae: bytes, sig: bytes) -> bool:
            return verify_with_pem(pub_pem, pae, sig)

    try:
        verdict = verify_ledger(
            capsule_dir,
            None,
            verify_fn,
            observed_epoch=observed_epoch,
            merkle_log=merkle_log,
            root_public_pem=root_pem,
            pinned_public_pem=pinned_pem,
        )
    finally:
        if merkle_log is not None:
            merkle_log.close()
    code = exit_code_for(verdict)
    if as_json:
        record = verification_record(verdict, pinned=pinned_pem is not None)
        record = record.model_validate(visible_verdict(record.model_dump(mode="json")))
        typer.echo(record.model_dump_json(indent=2))
        raise typer.Exit(code=code)
    if verdict.ok and root_pem is not None:
        console.print("[green]✓ ledger OK[/green]")
        console.print(
            f"  checkpoint signature verified with the current key (keyid "
            f"{safe(verdict.current_keyid)}) after {safe(verdict.rotations)} rotation(s) from "
            "--root-pubkey",
            soft_wrap=True,
        )
        console.print(
            "  --pubkey is the current key"
            if pinned_pem is not None
            else "  no --pubkey: a rotation removed by the old key, or a copy from before "
            "it, is not detected; pass the newest public key as --pubkey to require it",
            soft_wrap=True,
        )
        console.print(f"  {safe(_MERKLE_INCLUSION_LINES[verdict.merkle_inclusion])}")
    elif verdict.ok and verify_fn is not None:
        console.print("[green]✓ ledger OK[/green]")
        console.print("  checkpoint signature verified (--pubkey)")
        console.print(f"  {safe(_MERKLE_INCLUSION_LINES[verdict.merkle_inclusion])}")
    elif verdict.ok:
        # Review trust-evidence-10: without the key the check is structural, and a
        # ledger edited then re-anchored with ANY key passes it. Never print an
        # unqualified OK for that; exit 0 stays (the documented structural meaning).
        console.print("[yellow]✓ ledger structure consistent — signature NOT VERIFIED[/yellow]")
        console.print(
            "  no --pubkey: chains, epoch and anchor are self-consistent, but an edited "
            "ledger re-anchored with any key also passes; verify with the signer's key"
        )
        console.print(f"  {safe(_MERKLE_INCLUSION_LINES[verdict.merkle_inclusion])}")
    else:
        console.print(f"[red]✗ {safe(verdict.exit.name)}[/red] (exit {safe(code)})")
        for reason in verdict.reasons:
            console.print(f"  - {safe(reason)}")
    note = unanchored_note(verdict)
    if note is not None:
        console.print(f"  [yellow]![/yellow] {safe(note)}", soft_wrap=True)
    raise typer.Exit(code=code)


_MERKLE_INCLUSION_LINES = {
    MERKLE_INCLUSION_LOG: "Merkle inclusion: checked against the Merkle log (--merkle-db)",
    MERKLE_INCLUSION_SELF_CONSISTENT: (
        "Merkle inclusion: merkle block self-consistent only — it is unsigned and was "
        "not compared with any log; pass --merkle-db to check inclusion"
    ),
    MERKLE_INCLUSION_NONE: "Merkle inclusion: no claim (no merkle block)",
}


def ledger_status_streams(capsule_dir: Path) -> list[str]:
    """The evidence streams of the capsule that have a sidecar chain."""
    return [
        stream
        for stream in _discover_jsonl_streams(capsule_dir)
        if (capsule_dir / ".ledger" / f"{stream}.chain.json").exists()
    ]


def ledger_status_row(capsule_dir: Path, stream: str) -> dict[str, object]:
    """The head of one stream's chain, as ``status --format json`` prints it."""
    verdict = verify_chain(capsule_dir, stream)
    return {
        "stream": stream,
        "seq_high": verdict.seq_high,
        "record_count": verdict.record_count,
        "head_link_hash": "sha256:" + verdict.head_link_hash if verdict.head_link_hash else "",
        "status": verdict.tamper_class.value,
        "jsonl_present": jsonl_path_for(capsule_dir, stream).exists(),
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
    require_choice(fmt, "--format", ("table", "json"))
    capsule_dir = _resolve_capsule(capsule)
    rows = [ledger_status_row(capsule_dir, s) for s in ledger_status_streams(capsule_dir)]

    if not rows:
        err_console.print("[red]No sidecar chains found (run `nova ledger anchor`).[/red]")
        raise typer.Exit(code=1)

    if fmt == "json":
        typer.echo(json.dumps({"streams": rows}, indent=2))
        return

    for row in rows:
        console.print(
            f"{safe(row['stream']):<18} seq_high={safe(format(row['seq_high'], '<4'))} "
            f"records={safe(format(row['record_count'], '<4'))} status={safe(row['status'])}"
        )
