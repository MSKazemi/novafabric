"""``nova export-blob`` — batch capsule export with a signed completeness manifest.

Experimental (ADR-0141). Selects capsules (explicit ids/paths or a time-range
scan), writes them content-addressed to a destination via the existing storage
adapters, and emits one Ed25519/DSSE-signed ``export-manifest.json`` written
last — so a recipient can verify integrity AND completeness offline with
``nova verify export-manifest.json --public-key <pem>``.

Named ``export-blob`` (flat, like the rest of the ``export-*`` family) rather
than the ADR's ``nova export blob``: ADR-0140 shipped ``nova export --html``
as a plain command, so ``export`` cannot also be a command group. Recorded as
a deviation in ADR-0141's implementation status.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Optional

import typer
from rich.console import Console

from novafabric._command_line import gap, nova_command
from novafabric._safe_path import publish_bytes, publish_text
from novafabric.cli._markup import safe as escape
from novafabric.cli._path_arg import require_local_path

console = Console(emoji=False)
err_console = Console(emoji=False, stderr=True)
_VERIFY_EXPORT = nova_command(
    "nova verify", gap("export-manifest.json"), options=[("--public-key", gap("pem"))]
)


def export_blob_cmd(
    dest: Annotated[
        str,
        typer.Option(
            "--dest",
            help=(
                # `\[` escapes the bracket for Rich, which parses "[/prefix]"
                # as a closing markup tag and raises MarkupError otherwise (B5).
                # Same convention as cli/verify.py and cli/_extras.py.
                r"Destination: a local directory or file:///path (always works) "
                r"or s3://bucket\[/prefix] "
                "(any S3-compatible endpoint; set NOVA_S3_ENDPOINT_URL for a private one). "
                "azure:// and gcs:// are planned (ADR-0141 P2)."
            ),
        ),
    ],
    capsule: Annotated[
        Optional[list[str]],
        typer.Option(
            "--capsule",
            "-c",
            help=(
                "Capsule id (under the capsule dir) or capsule path; repeatable. "
                "Mutually exclusive with --since/--until."
            ),
        ),
    ] = None,
    capsule_dir: Annotated[
        Optional[Path],
        typer.Option(
            "--capsule-dir",
            help="Capsule root to select from (default: $NOVAFABRIC_HOME/capsules).",
        ),
    ] = None,
    query: Annotated[
        Optional[str],
        typer.Option(
            "--query",
            help=(
                "Select capsules by an ADR-0129 query filter, e.g. "
                "\"model = 'gpt-4o'\" or \"status = 'error'\". Composes with "
                "--since/--until; mutually exclusive with --capsule. The "
                "parsed query is recorded in the export manifest."
            ),
            show_default=False,
        ),
    ] = None,
    since: Annotated[
        Optional[str],
        typer.Option(
            "--since",
            help="Only capsules with created_at >= this RFC 3339 timestamp (inclusive).",
        ),
    ] = None,
    until: Annotated[
        Optional[str],
        typer.Option(
            "--until",
            help="Only capsules with created_at <= this RFC 3339 timestamp (inclusive).",
        ),
    ] = None,
    key: Annotated[
        Optional[Path],
        typer.Option(
            "--key",
            help=(
                "PEM-encoded ed25519 private key to sign the manifest "
                "(default: the NovaFabric keyring key, generated if absent)."
            ),
        ),
    ] = None,
    worm: Annotated[
        bool,
        typer.Option(
            "--worm",
            help=(
                "Write members and manifest under WORM retention at the destination "
                "(S3 Object Lock COMPLIANCE via the existing adapter; local dirs get "
                "best-effort read-only files). Blobs already present are checked and "
                "locked too; if one cannot be, it is listed and the exit code is 1. "
                "Records the intent in the manifest."
            ),
        ),
    ] = False,
    worm_retention_days: Annotated[
        int,
        typer.Option(
            "--worm-retention-days",
            min=1,
            max=36_500,
            help="Retention window in days for --worm (default: 365).",
        ),
    ] = 365,
    strict: Annotated[
        bool,
        typer.Option(
            "--strict",
            help=(
                "A seal that exists must cover everything. "
                "Refuse (exit 1, nothing written) a member holding any file its seal does "
                "not cover: added after sealing, or sealed before per-file digests. Without "
                "it, added files are left out and listed, and the older seal is recorded. "
                "An unsealed member still exports."
            ),
        ),
    ] = False,
    allow_unsafe_skips: Annotated[
        bool,
        typer.Option(
            "--allow-unsafe-skips",
            help=(
                "Permit export when a member's redaction-proof.json records "
                "unsafe_skips entries (mirrors nova export-evidence)."
            ),
        ),
    ] = False,
    out: Annotated[
        Optional[Path],
        typer.Option(
            "--out",
            help=(
                "Also write a local copy of export-manifest.json to this path. That copy "
                "holds no member blobs: verify it with --dest <the export destination>."
            ),
        ),
    ] = None,
    public_key_out: Annotated[
        Optional[Path],
        typer.Option(
            "--public-key-out",
            help=(
                "Write the signer's public key PEM here, for out-of-band distribution "
                "to manifest verifiers."
            ),
        ),
    ] = None,
) -> None:
    """Export a batch of capsules with a signed, verifiable completeness manifest.

    Members are written content-addressed under ``objects/<sha256>`` at the
    destination — already-present blobs are skipped, so re-runs are idempotent
    and an interrupted export resumes. The signed ``export-manifest.json`` is
    written LAST: its presence means the batch is complete. Source capsules are
    never modified. A capsule with capture_incomplete or capture_tampered still
    exports; its flags are printed. A capsule holding a symbolic link refuses the batch
    (exit 2, nothing written): packing never follows a link. So does a member
    whose capsule.yaml or redaction-proof.json is present but unusable (a FIFO,
    directory); in a --since/--until/--query scan such a capsule refuses the
    selection (exit 1) instead of silently dropping out of the batch. A
    capsule the filter cannot be applied to (no parsable created_at, or with
    --query an unreadable manifest or record) is left out and named on stderr.
    A folder with capsule records or a seal and no capsule.yaml, or one that
    cannot be read, is left out too: the batch is written, the folder is named on
    stderr and in the manifest, and the exit code is 1. A capture that still runs
    is listed the same way and does not change the exit code.

    Scope: batch (N capsules).

    \b
    Examples:
      # Export two capsules by id to a local directory
      nova export-blob --dest ./exports/audit-q3 -c 01HX… -c 01HY…

      # Export everything captured in a time window
      nova export-blob --dest ./exports/w27 --since 2026-06-29 --until 2026-07-05

      # S3-compatible destination with WORM retention
      nova export-blob --dest s3://audit-bucket/exports/2026-07/ --worm --worm-retention-days 2555

      # Explicit signing key + save the public key for the recipient
      nova export-blob --dest ./out -c 01HX… --key ed25519.pem --public-key-out export.pub.pem
    """
    require_local_path(capsule_dir, "--capsule-dir")
    from novafabric._capsule_incomplete import RUNNING
    from novafabric._oneline import one_line
    from novafabric.capsule._held import check_held_output
    from novafabric.capsule._manifest_write import (
        SealedCapsuleError,
        check_export_directory,
    )
    from novafabric.compliance.export._seal_guard import (
        CapsuleSealInvalidError,
        StrictCoverageError,
    )
    from novafabric.evidence.signing import LocalSigner
    from novafabric.export_blob.destinations import (
        DestinationError,
        LocalDirDestination,
        resolve_destination,
        worm_retain_until,
    )
    from novafabric.export_blob.models import MANIFEST_FILENAME, WormIntent
    from novafabric.export_blob.packing import (
        CapsulePackError,
        CapsulePackLinkError,
        DuplicateCapsuleIdError,
    )
    from novafabric.export_blob.service import (
        ExportSelectionError,
        KeyringSigner,
        UnsafeSkipsExportError,
        export_batch,
        seal_coverage_notes,
        select_capsules,
        trust_flag_notes,
    )
    from novafabric.query.indexer import first_ids
    from novafabric.storage._s3_worm import WormLockUnverifiedError

    # An empty destination resolved to the working directory, and the blobs went there.
    if not dest.strip():
        raise typer.BadParameter("must not be empty", param_hint="'--dest'")

    # A scan of a mistyped root finds nothing and would sign an empty batch.
    if capsule_dir is not None and not capsule_dir.is_dir():
        err_console.print(
            f"[red]Error:[/red] --capsule-dir is not a directory: {escape(str(capsule_dir))}",
            soft_wrap=True,
        )
        raise typer.Exit(code=1)

    try:
        selection = select_capsules(
            capsule, root=capsule_dir, since=since, until=until, query=query
        )
    except ExportSelectionError as exc:
        err_console.print(f"[red]Error:[/red] {escape(exc)}")
        raise typer.Exit(code=1)
    if selection.unusable:
        err_console.print(
            f"[yellow]![/yellow] {len(selection.unusable)} unusable capsule(s) were left "
            f"out of the batch: {escape(first_ids(selection.unusable))}",
            soft_wrap=True,
        )

    try:
        destination = resolve_destination(dest, worm_retention_days=worm_retention_days)
    except DestinationError as exc:
        err_console.print(f"[red]Error:[/red] {escape(str(exc))}", soft_wrap=True)
        raise typer.Exit(code=1)

    signer: LocalSigner | KeyringSigner
    if key is not None:
        try:
            signer = LocalSigner(key)
        except (OSError, ValueError) as exc:
            err_console.print(f"[red]Failed to load signing key:[/red] {escape(exc)}")
            raise typer.Exit(code=1)
    else:
        signer = KeyringSigner()

    worm_intent = (
        WormIntent(mode="compliance", retain_until=worm_retain_until(worm_retention_days))
        if worm
        else None
    )

    try:
        # Before any blob: --worm also changes blobs already at the destination,
        # and the --dest option check does not read a file: URI.
        if isinstance(destination, LocalDirDestination):
            check_export_directory(destination.root)
            check_held_output(destination.root / MANIFEST_FILENAME)
        result = export_batch(
            selection,
            destination,
            signer,
            worm=worm_intent,
            allow_unsafe_skips=allow_unsafe_skips,
            strict=strict,
        )
    except (
        UnsafeSkipsExportError,
        CapsulePackLinkError,
        DuplicateCapsuleIdError,
        CapsuleSealInvalidError,
    ) as exc:
        # A capsule holding a symlink is refused like an unsafe-skips one:
        # nothing is written, and re-running will not change the answer.
        err_console.print(f"[red]Export refused:[/red] {escape(exc)}")
        raise typer.Exit(code=2)
    except SealedCapsuleError as exc:
        err_console.print(f"[red]Export refused:[/red] {escape(str(exc))}", soft_wrap=True)
        raise typer.Exit(code=2)
    except StrictCoverageError as exc:
        err_console.print(f"[red]Export refused:[/red] {escape(str(exc))}", soft_wrap=True)
        raise typer.Exit(code=1)
    except (CapsulePackError, DestinationError, OSError, WormLockUnverifiedError) as exc:
        # Never blocks a user workload: report, exit non-zero, leave the
        # partial (manifest-less, resumable) state in place.
        err_console.print(
            f"[red]Export failed (resumable — re-run to finish):[/red] {escape(str(exc))}",
            soft_wrap=True,
        )
        raise typer.Exit(code=1)

    manifest = result.manifest
    # The batch is at the destination by now: a local copy that cannot be written is
    # named after the summary, which the caller still needs.
    unwritten: list[str] = []
    if out is not None:
        text = json.dumps(manifest.to_json_dict(), indent=2) + "\n"
        try:
            publish_text(out, text, chosen=True, encoding=None, parents=True)
        except OSError as exc:
            unwritten.append(f"--out {out}: {exc.strerror or exc}")
    if public_key_out is not None:
        try:
            publish_bytes(public_key_out, signer.public_pem, chosen=True)
        except OSError as exc:
            unwritten.append(f"--public-key-out {public_key_out}: {exc.strerror or exc}")

    running = [name for name, reason in selection.left_out if reason == RUNNING]
    left_out = [(name, why) for name, why in selection.left_out if why != RUNNING]
    console.print(
        f"{'[yellow]![/yellow]' if left_out else '[green]✓[/green]'} "
        f"Exported {escape(manifest.count)} capsule(s) to {escape(dest)} "
        f"({escape(result.written)} written, {escape(result.skipped)} already present)"
    )
    console.print(f"  export_id:    {escape(manifest.export_id)}")
    console.print(f"  batch_digest: {escape(manifest.batch_digest)}")
    console.print(f"  manifest:     {escape(dest.rstrip('/'))}/{escape(MANIFEST_FILENAME)}")
    if manifest.worm is not None:
        console.print(f"  worm:         compliance until {escape(manifest.worm.retain_until)}")
    # A store's manifest is verified from a local file, which has no blobs beside it.
    verify_with = _VERIFY_EXPORT
    if dest.startswith("s3://"):
        verify_with = nova_command(
            "nova verify",
            gap("export-manifest.json"),
            options=[("--public-key", gap("pem")), ("--dest", dest)],
        )
    console.print(f"  verify with:  {escape(verify_with)}", soft_wrap=True)
    for note in [
        *seal_coverage_notes(manifest.extensions),
        *trust_flag_notes(manifest.extensions),
    ]:
        err_console.print(f"[yellow]![/yellow] {escape(note)}", soft_wrap=True)
    for name in running:
        err_console.print(
            f"[yellow]![/yellow] not in this batch: {escape(one_line(name, 255))} "
            f"({escape(RUNNING)})",
            soft_wrap=True,
        )
    if left_out:
        err_console.print(
            f"[red]Error:[/red] the batch is NOT complete: {len(left_out)} folder(s) were "
            "left out (a capture that stopped early, damage, or no permission):",
            soft_wrap=True,
        )
        for name, why in left_out:
            err_console.print(
                f"  {escape(one_line(name, 255))} ({escape(why)})", soft_wrap=True
            )
    if result.unlocked:
        err_console.print(
            f"[red]Error:[/red] --worm was NOT applied to {len(result.unlocked)} of "
            f"{escape(result.written + result.skipped)} member blob(s):"
        )
        for content_hash, reason in result.unlocked.items():
            err_console.print(f"  {escape(content_hash)}: {escape(reason)}", soft_wrap=True)
    for failure in unwritten:
        err_console.print(f"[red]Error:[/red] not written: {escape(failure)}", soft_wrap=True)
    if unwritten:
        raise typer.Exit(code=2)  # as for any path that cannot be written
    if left_out or result.unlocked:
        raise typer.Exit(code=1)
