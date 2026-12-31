"""nova backup / nova restore — evidence-grade backup sets (ADR-0181, experimental).

``nova backup create`` builds a ``.tar.gz`` backup set: for the local profile,
a live-writer-safe registry snapshot, the capsule directories, and a
secret-redacted config; ``--profile pg`` adds a ``pg_dump --format=custom``
member (the DSN is never logged or stored — the manifest carries only the
redacted host/dbname). The manifest is DSSE-signed when a local NovaSeal
profile is configured, or honestly ``unsigned`` otherwise. Key material NEVER
enters a set (normative deny-filter).

``nova backup verify`` checks a set fully offline: every member hash against
the manifest, plus the DSSE signature when present. Exit 1 on any mismatch.

``nova restore`` (local profile) runs the spec's normative order: verify the
set → prepare the home → extract → migrate → replay crypto-shreds → run the
verification chain. Restore of a pg-dump set is the ``pg_restore`` runbook
(``docs/ops/backup-restore.md`` §1.2) — not automated in this slice.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Optional

import typer
from rich.console import Console

from novafabric._command_line import nova_command
from novafabric.cli._markup import safe as escape
from novafabric.cli._path_arg import require_local_path

app = typer.Typer(
    name="backup",
    help="Evidence-grade local backup sets: create, verify (experimental, ADR-0181).",
    no_args_is_help=True,
)

console = Console(emoji=False)
err_console = Console(emoji=False, stderr=True)


@app.command("create")
def create(
    output: Annotated[
        Optional[Path],
        typer.Option(
            "--output",
            "-o",
            help="Target .tar.gz file (or existing directory). "
            "Default: ./nova-backup-<set_id>.tar.gz",
            show_default=False,
        ),
    ] = None,
    home: Annotated[
        Optional[Path],
        typer.Option(
            "--home",
            help="NovaFabric home to back up (default: NOVAFABRIC_HOME or ~/.novafabric).",
            show_default=False,
        ),
    ] = None,
    profile: Annotated[
        str,
        typer.Option(
            "--profile",
            help="Backup profile: 'local' (SQLite deployment), 'pg' "
            "(adds a pg_dump --format=custom member), or 'manifest' "
            "(WORM object-store deployments: chain heads + checkpoints, "
            "no blobs — ADR-0216 D6).",
        ),
    ] = "local",
    backend: Annotated[
        Optional[str],
        typer.Option(
            "--backend",
            help="Object-store backend for --profile manifest: "
            "s3 | minio | ceph_rgw, with the bucket in NOVA_S3_BUCKET. "
            "azure_blob and gcs have no bucket setting yet.",
            envvar="NOVA_OCS_BACKEND",
            show_default=False,
        ),
    ] = None,
    tenant: Annotated[
        Optional[list[str]],
        typer.Option(
            "--tenant",
            help="Scope the manifest listing to these tenant(s) (repeatable).",
            show_default=False,
        ),
    ] = None,
    allow_pending_wal: Annotated[
        bool,
        typer.Option(
            "--allow-pending-wal",
            help="Proceed with --profile manifest even when the local WAL has "
            "pending or dead-lettered un-chained uploads (the gap is recorded in "
            "the listing).",
        ),
    ] = False,
    wal_db: Annotated[
        Optional[Path],
        typer.Option(
            "--wal-db",
            help="--profile manifest: the object-store client's local WAL database. "
            "Uploads still in it (pending or dead-lettered) are in no chain yet, so "
            "the set refuses them unless --allow-pending-wal. Without it the WAL "
            "is not checked, and the command says so.",
            show_default=False,
        ),
    ] = None,
    deep: Annotated[
        bool,
        typer.Option(
            "--deep",
            help="--profile manifest: fully verify every chain at create time "
            "(read_chain integrity), not just pin the heads.",
        ),
    ] = False,
    dsn: Annotated[
        Optional[str],
        typer.Option(
            "--dsn",
            help="Postgres DSN for --profile pg (default: NOVA_DSN or "
            "NOVAFABRIC_POSTGRES_DSN). Never logged; the manifest stores only "
            "the redacted host/dbname.",
            show_default=False,
        ),
    ] = None,
    include_keys: Annotated[
        bool,
        typer.Option(
            "--include-keys",
            help="ALSO pack the signing keyring and novaseal.yaml + its "
            "key/cert PEMs (ADR-0216 D4). Default off: key material never "
            "travels in a set unless explicitly opted in. A set created with "
            "this flag requires key-custody care.",
        ),
    ] = False,
) -> None:
    """Create a backup set of the local stores (ADR-0216).

    Backs up the registry, capsules, incidents, metadata, PII DEK store,
    seal transparency log, TSA nonces, ratchet state, dashboard state, spool,
    erasure receipts, the erasure queue, import receipts, the audit log, and a
    secret-redacted config. API tokens, url_registry.yaml, promote-signers.yaml
    and evidence-trusted-keys.pem are not in a set; the coverage table names
    them. Nor are sessions, Evidence Bundles, signed promotion bundles, replays,
    dashboards and some other stores, named there when they hold files: back
    those up yourself. SQLite stores are snapshotted
    with the online-backup API, so live writers are safe. The signed manifest
    carries a coverage table — what was NOT captured is recorded, never
    silent. Signing keys are excluded unless --include-keys. Connection
    strings are treated as secrets: the DSN never appears in the set, the
    manifest, or any output. A symbolic link under capsules/, runs/, spool/
    or seal/ratchet/ refuses the backup: the copy never follows a link.

    The capsule store is found the way capture finds it: $NOVAFABRIC_CAPSULE_DIR
    when set (for example the Docker layout's /data/capsules), else
    <home>/capsules. A store outside the home travels as external/capsule-dir/
    and `nova restore` puts it back under the same rule on the target.

    NOTE: the default set includes the PII DEK store (dek.db) so restored PII
    stays readable — treat backup sets as sensitive artifacts and store them
    encrypted at rest.

    \b
    Examples:
      nova backup create
      nova backup create -o /mnt/backups/
      nova backup create -o nightly.tar.gz --include-keys
      nova backup create --profile pg --dsn postgresql://…  -o pg-nightly.tar.gz
    """
    require_local_path(home, "--home")
    require_local_path(wal_db, "--wal-db")
    from novafabric._paths import nova_home
    from novafabric.backup.create import BackupCreateError, create_backup

    resolved_home = home or nova_home()
    resolved_output = output or Path.cwd()

    try:
        result = create_backup(
            resolved_output,
            home=resolved_home,
            profile=profile,
            dsn=dsn,
            include_keys=include_keys,
            backend=backend,
            tenants=tenant,
            allow_pending_wal=allow_pending_wal,
            deep=deep,
            wal_db_path=wal_db,
        )
    except BackupCreateError as exc:
        err_console.print(f"[red]✗[/red] {escape(exc)}")
        # ADR-0192 wired source: a backup you cannot take is a recoverability
        # guarantee already gone — `critical`.
        from novafabric.events.sources import emit_backup_failed_alert  # noqa: PLC0415

        emit_backup_failed_alert(
            operation="create", target=str(resolved_output), reason=str(exc)
        )
        raise typer.Exit(code=1) from exc

    manifest = result.manifest
    if manifest.signing_status == "signed":
        sig_line = "[green]signed[/green] (DSSE, NovaSeal local profile)"
    else:
        sig_line = f"[yellow]unsigned[/yellow] — {manifest.signing_detail}"

    console.print(f"[green]✓[/green] Backup set written: {escape(result.archive_path)}")
    console.print(f"  set_id:  {escape(manifest.set_id)}")
    console.print(f"  profile: {escape(manifest.profile)}")
    console.print(f"  members: {len(manifest.members)}")
    console.print(f"  signing: {sig_line}")
    if profile == "manifest" and wal_db is None:
        console.print(
            "  [yellow]![/yellow] the local WAL was not checked — uploads not yet "
            "chained would be missing from this set; pass --wal-db to check it"
        )
    if manifest.coverage:
        console.print("  coverage:")
        for entry in manifest.coverage:
            marks = {"included": "[green]✓[/green]", "absent": "[dim]-[/dim]"}
            mark = marks.get(entry.status, "[yellow]![/yellow]")
            line = f"    {mark} {entry.component}: {entry.status}"
            if entry.detail:
                line += f" — {escape(entry.detail)}"
            console.print(line)
    if manifest.includes_keys:
        console.print(
            "[yellow]⚠ This set contains KEY MATERIAL — store it with key-backup "
            "custody rules (docs/novaseal-key-management.md), never alongside "
            "ordinary data backups.[/yellow]"
        )
    verify_line = nova_command("nova backup verify", str(result.archive_path))
    # Not folded: a folded line does not run.
    console.print(f"[dim]Verify with: {escape(verify_line)}[/dim]", soft_wrap=True)


SIGNER_KEY_HELP = (
    "Pin the set's signer (ADR-0331): a PEM public key or certificate file, or a "
    "sha256: SPKI fingerprint as `nova backup verify` prints it. The set passes "
    "only if it is signed with this key; an unusable key file exits 2."
)


def _resolve_signer_key_or_exit(value: Optional[str]) -> Optional[str]:
    """The pinned fingerprint for *value*, or exit 2 when it is unusable.

    Exit 2 is Click's usage-error code: the set was not checked at all, so this
    is not a verification failure and raises no backup-failed alert.
    """
    if value is None:
        return None
    from novafabric.backup.verify import SignerKeyError, resolve_signer_key

    try:
        return resolve_signer_key(value)
    except SignerKeyError as exc:
        err_console.print(f"[red]✗[/red] --signer-key: {escape(exc)}")
        raise typer.Exit(code=2) from exc


@app.command("verify")
def verify(
    set_path: Annotated[
        Path,
        typer.Argument(
            help="Backup-set archive (.tar.gz) to verify offline.",
        ),
    ],
    signer_key: Annotated[
        Optional[str],
        typer.Option(
            "--signer-key",
            help=SIGNER_KEY_HELP,
            show_default=False,
        ),
    ] = None,
) -> None:
    """Verify a backup set offline against its manifest (exit 1 on any mismatch).

    Recomputes every member's SHA-256 and, when the set is signed, verifies the
    manifest's DSSE envelope. Requires no live deployment, network, or private
    keys.

    The envelope carries its own signing certificate, so without --signer-key a
    valid signature shows the manifest is intact, not who signed it. With
    --signer-key the set passes only if it was signed with that key (ADR-0331);
    a mismatch exits 1 and names both keys, an unusable key file exits 2.

    \b
    Examples:
      nova backup verify nova-backup-01J....tar.gz
      nova backup verify set.tar.gz --signer-key /etc/novafabric/seal.crt
      nova backup verify set.tar.gz --signer-key sha256:3f1c…
    """
    from novafabric.backup.verify import BackupVerifyError, verify_backup

    pinned = _resolve_signer_key_or_exit(signer_key)
    try:
        result = verify_backup(set_path, signer_key=pinned)
    except (BackupVerifyError, OSError) as exc:
        # OSError is caught deliberately: pointing --set at a directory or an
        # unreadable file is a routine operator mistake, and `verify_backup`
        # does not currently wrap those into BackupVerifyError, so they used
        # to surface as a raw traceback with exit 0-by-accident instead of a
        # clean failure. A verification command must fail legibly.
        # Escaped: the message can carry text from the archive (A72 review).
        err_console.print(f"[red]✗[/red] {escape(str(exc))}")
        # ADR-0192 wired source. This branch matters at least as much as the
        # `not result.ok` one below: a set that cannot even be read is a
        # backup that does not exist for recovery purposes.
        from novafabric.events.sources import emit_backup_failed_alert  # noqa: PLC0415

        emit_backup_failed_alert(
            operation="verify", target=str(set_path), reason=str(exc)
        )
        raise typer.Exit(code=1) from exc

    # Set id, profile, member paths and errors come from the archive, which
    # anyone can craft: printed as text, never as Rich markup (a "[/]" in a
    # member path raised MarkupError; "[link=…]" rendered as a link).
    console.print(f"Set:     {escape(result.set_id)} ({escape(result.profile)})")
    console.print(f"Members: {len(result.ok_members)} ok / {len(result.checks)} total")
    if result.includes_keys:
        console.print(
            "[yellow]⚠ This set contains KEY MATERIAL (created with "
            "--include-keys) — handle with key-custody care.[/yellow]"
        )

    if result.signer_pinned is True:
        console.print(
            "Signing: [green]DSSE signature valid[/green] and made with the pinned "
            f"signer key\n         signer key {escape(result.pinned_signer_fingerprint)}",
            soft_wrap=True,
        )
    elif result.signature_verified is True:
        # The envelope carries its own certificate: a valid signature shows the
        # manifest was signed by *that* key, not by this deployment's.
        signers = ", ".join(result.signer_fingerprints) or "(key could not be read)"
        console.print(
            "Signing: [green]DSSE signature valid[/green] under the key the set carries\n"
            f"         signer key {escape(signers)}\n"
            "         This does not show who signed it: compare the signer key with your "
            "signing certificate's (docs/cli-reference.md, nova backup verify).",
            soft_wrap=True,
        )
    elif result.signature_verified is False:
        console.print("Signing: [red]DSSE signature INVALID[/red]")
    else:
        console.print("Signing: [yellow]unsigned[/yellow] (hash integrity only)")

    for check in result.mismatched:
        err_console.print(f"[red]✗ mismatch[/red] {escape(check.path)}", soft_wrap=True)
    for check in result.missing:
        err_console.print(f"[red]✗ missing[/red]  {escape(check.path)}", soft_wrap=True)
    for error in result.errors:
        err_console.print(f"[red]✗[/red] {escape(error)}")

    if not result.ok:
        err_console.print("[red]✗ Backup set verification FAILED[/red]")
        # ADR-0192 wired source: a backup you cannot verify is as good as
        # absent, and it is usually discovered at the worst moment.
        from novafabric.events.sources import emit_backup_failed_alert  # noqa: PLC0415

        emit_backup_failed_alert(
            operation="verify",
            target=str(set_path),
            reason=(
                f"{len(result.mismatched)} mismatched, {len(result.missing)} missing, "
                f"{len(result.errors)} error(s)"
            ),
        )
        raise typer.Exit(code=1)
    console.print("[green]✓ Backup set verified[/green]")


def restore_cmd(
    set_path: Annotated[
        Path,
        typer.Argument(
            help="Backup-set archive (.tar.gz) to restore from (local profile).",
        ),
    ],
    home: Annotated[
        Optional[Path],
        typer.Option(
            "--home",
            help="Target NovaFabric home (default: NOVAFABRIC_HOME or ~/.novafabric).",
            show_default=False,
        ),
    ] = None,
    force: Annotated[
        bool,
        typer.Option(
            "--force",
            help="Restore into a non-empty home: existing data is moved aside "
            "into a timestamped .pre-restore-…/ directory (never deleted). For a "
            "pg-dump set, also overwrite a target database that has tables: after a "
            "safety dump, its schemas are replaced in one transaction (needs psql).",
        ),
    ] = False,
    restore_keys: Annotated[
        bool,
        typer.Option(
            "--restore-keys",
            help="Restore key_material members from a set created with "
            "--include-keys (ADR-0216 D4). Default off: key members are "
            "skipped — key restoration requires an explicit opt-in on both "
            "the create and restore side.",
        ),
    ] = False,
    dsn: Annotated[
        Optional[str],
        typer.Option(
            "--dsn",
            help="Target Postgres DSN when restoring a pg-dump set (default: "
            "NOVA_DSN or NOVAFABRIC_POSTGRES_DSN). Never logged.",
            show_default=False,
        ),
    ] = None,
    backend: Annotated[
        Optional[str],
        typer.Option(
            "--backend",
            help="Object-store backend when restoring a manifest-only set: "
            "s3 | minio | ceph_rgw, with the bucket in NOVA_S3_BUCKET. "
            "azure_blob and gcs have no bucket setting yet.",
            envvar="NOVA_OCS_BACKEND",
            show_default=False,
        ),
    ] = None,
    sample: Annotated[
        int,
        typer.Option(
            "--sample",
            min=0,
            help="Manifest-only sets: spot-check this many capsule payload "
            "hashes against the live bucket (0 = off).",
        ),
    ] = 0,
    signer_key: Annotated[
        Optional[str],
        typer.Option(
            "--signer-key",
            help=SIGNER_KEY_HELP + " A set signed with another key is refused "
            "before anything is written.",
            show_default=False,
        ),
    ] = None,
) -> None:
    """Restore a local-profile backup set, then run the verification chain.

    Normative order (ADR-0181 / backup-restore-v0 spec): verify the set →
    prepare the home → extract → migrate to head → replay crypto-shreds
    (shredded data stays shredded) → doctor storage check + seal log verify.
    The restore is complete ONLY when verification passes — there is no flag
    to skip it. Exit 1 on any failed step.

    pg-dump sets restore automatically (ADR-0217): a non-empty target DB is
    refused without --force. With --force, a pre-flight first refuses a schema
    that holds an extension or a dump script psql could run a command from,
    then a safety dump is taken, and the dump's schemas are replaced and the
    dump replayed in one psql transaction (needs psql). An empty target is
    restored with pg_restore in one transaction. Failure leaves the DB
    unchanged. Then
    alembic migrations, manifest-anchored row counts, and RLS enforcement
    are verified. The DSN is never logged.

    \b
    Examples:
      nova restore nova-backup-01J….tar.gz
      nova restore set.tar.gz --home /srv/novafabric --force
      nova restore pg-nightly.tar.gz --dsn postgresql://…
      nova restore set.tar.gz --signer-key /etc/novafabric/seal.crt
    """
    require_local_path(home, "--home")
    from novafabric._paths import nova_home
    from novafabric.backup.restore import RestoreError, restore_backup
    from novafabric.backup.restore_manifest import BucketUnreachableError

    pinned = _resolve_signer_key_or_exit(signer_key)
    resolved_home = home or nova_home()

    try:
        result = restore_backup(
            set_path,
            home=resolved_home,
            force=force,
            restore_keys=restore_keys,
            dsn=dsn,
            backend=backend,
            sample=sample,
            signer_key=pinned,
        )
    except RestoreError as exc:
        # Escaped: refusals name member paths from the archive (A72 review).
        # Unfolded: a refusal can end in a command that is to be pasted.
        err_console.print(f"[red]✗[/red] {escape(str(exc))}", soft_wrap=True, emoji=False)
        from novafabric.events.sources import emit_backup_failed_alert  # noqa: PLC0415

        emit_backup_failed_alert(
            operation="restore", target=str(set_path), reason=str(exc)
        )
        # Exit 2 = the listed bucket is unreachable (manifest-only sets) —
        # distinct from a failed restore so operators can branch on it.
        raise typer.Exit(
            code=2 if isinstance(exc, BucketUnreachableError) else 1
        ) from exc

    # The set id, profile and step details carry archive and log text: printed
    # as text, so a crafted set cannot crash this report or hide the FAILED line.
    console.print(f"Set:  {escape(result.set_id)} ({escape(result.profile)})")
    console.print(f"Home: {escape(result.home)}")
    if result.moved_aside:
        console.print(f"Pre-existing data moved aside: {escape(result.moved_aside)}")
    for step in result.steps:
        mark = "[green]✓[/green]" if step.ok else "[red]✗[/red]"
        console.print(f"  {mark} {escape(step.name)}: {escape(step.detail)}")
        if step.command:  # unfolded and unstyled, so that it can be pasted
            console.print(
                step.command, soft_wrap=True, markup=False, highlight=False, emoji=False
            )
    for notice in result.notices:
        err_console.print(f"[yellow]⚠[/yellow] {escape(notice)}", soft_wrap=True)

    if not result.ok:
        from novafabric.events.sources import emit_backup_failed_alert  # noqa: PLC0415

        failed = ", ".join(step.name for step in result.steps if not step.ok)
        emit_backup_failed_alert(
            operation="restore", target=str(set_path), reason=f"failed steps: {failed}"
        )
        err_console.print(
            "[red]✗ Restore FAILED — verification did not pass; the restored "
            "deployment must not serve reads[/red]"
        )
        raise typer.Exit(code=1)
    console.print("[green]✓ Restore complete — verification chain passed[/green]")
