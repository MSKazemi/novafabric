"""``nova capsule delete`` — governed deletion of one local capsule.

Runs the same core as the ``/v0`` and ``nova serve`` delete routes
(:mod:`novafabric.server.capsule_delete`): legal holds always win (``--force``
included), WORM locks and NovaSeal seals refuse, and the capsule directory plus
its runs-cache rows are removed in a recoverable order. Success is printed and
``capsule.delete`` is audited only after the capsule is actually gone.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import typer
import yaml
from pydantic import ValidationError
from rich.console import Console

from novafabric import _paths as _nf_paths
from novafabric._capsule_fs import CapsuleEntryError
from novafabric.audit import AuditEventType, AuditLog, resolve_audit_log_path
from novafabric.cli._markup import safe as escape
from novafabric.storage._retention import RetentionPolicy, RetentionPolicyEngine

console = Console()
log = logging.getLogger(__name__)
app = typer.Typer(help="Manage capsule retention, deletion, and lifecycle.")

_ACTOR = "cli-user"


class RetentionRefusal(Exception):
    """A retention policy refuses this deletion (message says why)."""


def _check_retention(
    registry: str, capsule_dir: Path, *, age_days: int, force: bool
) -> list[str]:
    """Apply every retention policy found for *registry*; return the files applied.

    ``deletion_mode: prohibited`` always refuses. The retention window refuses
    unless *force*. A policy entry that cannot be read or is invalid -- malformed
    YAML, permission denied, a dangling link or directory -- refuses with
    ``retention_policy_unavailable`` (fail closed; ``--force`` does not skip it).

    Raises:
        RetentionRefusal: a policy refuses the deletion.
    """
    from novafabric.retention.holds import (
        RegistryStateUnreadableError,
        capsule_base_holds_root,
        retention_policy_paths,
    )

    applied: list[str] = []
    try:
        paths = retention_policy_paths(
            registry, extra_roots=(capsule_base_holds_root(capsule_dir),)
        )
    except RegistryStateUnreadableError as exc:
        raise RetentionRefusal(
            f"retention_policy_unavailable: {exc} (fail closed; --force does not skip this)"
        ) from exc
    for path in paths:
        try:
            policy = RetentionPolicy.from_yaml(path)
        except (OSError, ValueError, ValidationError, yaml.YAMLError, RecursionError) as exc:
            raise RetentionRefusal(
                f"retention_policy_unavailable: retention policy {path} is unreadable or "
                f"invalid (fail closed; --force does not skip this): {exc}"
            ) from exc
        applied.append(str(path))
        if policy.deletion_mode == "prohibited":
            raise RetentionRefusal(
                f"deletion_mode=prohibited in {path}: capsules in registry "
                f"'{registry}' are never deleted (--force does not override this)"
            )
        if force:
            continue
        allowed, reason = RetentionPolicyEngine(holds=[]).can_delete(policy, age_days=age_days)
        if not allowed:
            raise RetentionRefusal(f"{reason} (policy {path}; --force skips this check)")
    return applied


def _computed_age_days(run_dir: Path) -> int | None:
    """Whole days since the manifest's ``created_at``, or ``None`` when not measurable.

    Read the way the seal binds it (the signed payload when sealed), never
    following a link and bounded. An absent, unreadable or undated manifest, or a
    ``created_at`` in the future, gives ``None``: unknown, never a guess.
    """
    from novafabric._capsule_manifest import CapsuleManifestError, read_capsule_manifest

    try:
        manifest = read_capsule_manifest(run_dir, operation="nova capsule delete")
    except (CapsuleManifestError, CapsuleEntryError, OSError) as exc:
        log.warning("capsule delete: cannot read the manifest of %s: %s", run_dir, exc)
        return None
    if manifest is None:
        return None
    raw = manifest.data.get("created_at")
    try:
        if isinstance(raw, datetime):
            created = raw
        elif isinstance(raw, str):
            created = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        else:
            return None
    except ValueError:
        return None
    if created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    elapsed = datetime.now(tz=timezone.utc) - created
    return elapsed.days if elapsed.total_seconds() >= 0 else None


@app.command("delete")
def capsule_delete(
    capsule_id: str = typer.Argument(..., help="Capsule ID to delete"),
    registry: str = typer.Option(..., "--registry", "-r", help="Registry name"),
    age_days: Optional[int] = typer.Option(  # noqa: UP045
        None,
        "--age-days",
        help="Age of the capsule in days (used for retention check; default: 0). "
        "The audit entry records it as age_source=user beside the age computed from "
        "the manifest's created_at, when readable.",
    ),
    force: bool = typer.Option(
        False,
        "--force",
        help=(
            "Skip the retention-window check only. Legal holds, WORM locks, NovaSeal "
            "seals, deletion_mode=prohibited and unreadable WORM or policy files "
            "still refuse."
        ),
    ),
    capsule_dir: Optional[Path] = typer.Option(  # noqa: UP045
        None,
        "--capsule-dir",
        file_okay=False,
        help="Capsule store to delete from (default: NOVAFABRIC_CAPSULE_DIR, else "
        "$NOVAFABRIC_HOME/capsules).",
    ),
) -> None:
    """Delete a capsule, subject to legal holds, WORM, seals and retention policy.

    Removes the capsule directory and its index rows through the same governed
    core as the server delete routes, and reports success only once the capsule
    is gone. It also removes the run's lineage, local metadata-store and
    query-cache rows, then VACUUMs those SQLite databases, which takes time and
    free disk in proportion to their size. Deletion is refused when: any legal
    hold is active (holds are registry-global, and --force never overrides one);
    a WORM lock or NovaSeal seal protects the capsule; a retention policy sets
    deletion_mode=prohibited;
    a configured worm.db or retention-policy.yaml cannot be read
    (worm_state_unavailable / retention_policy_unavailable: fail closed, repair
    the file); or the capsule is inside a policy's retention window (the only
    check --force skips). Policies are read from
    $NOVAFABRIC_HOME/registries/<registry>/, the legacy
    ./.novafabric/registries/<registry>/ and the capsule store's
    ../registries/<registry>/; every one found applies. worm.db is read from
    every registry in those same locations; no worm.db anywhere means no local
    WORM lock is configured.

    Exit codes: 0 = deleted; 1 = refused, not found, or the delete failed (nothing
    is reported or audited as deleted); 4 = deleted, but the erasure is incomplete:
    a PostgreSQL metadata store is configured
    (NOVAFABRIC_METADATA_BACKEND=postgres) and is not cleared.

    Scope: single capsule.

    \b
    Examples:
      nova capsule delete <capsule-id> --registry my-registry

      # Skip the retention-window check (holds still win)
      nova capsule delete <capsule-id> --registry my-registry --force
    """
    from novafabric.registry.store import get_connection, init_schema
    from novafabric.retention.derived import drop_derived_rows, not_erased, scrub
    from novafabric.retention.holds import InvalidRegistryNameError, validate_registry_name
    from novafabric.server import capsule_delete as core

    store = capsule_dir if capsule_dir is not None else _nf_paths.default_capsule_dir()
    try:
        validate_registry_name(registry)
    except InvalidRegistryNameError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from None
    if not core.is_valid_run_id(capsule_id):
        console.print(f"[red]Invalid capsule id: {capsule_id!r}[/red]")
        raise typer.Exit(code=1)

    # A delete that was killed left the capsule aside; it is back for the checks
    # below, so that they apply to it, and moved aside again if one refuses.
    try:
        with core.interrupted_delete_restored(store, capsule_id):
            # Holds always win — every registry, --force included (ADR-0206 D2) — then WORM,
            # deletion_mode: prohibited in ANY registry, and seals. Checked before existence
            # so a held id is reported as held. Registry-global like the server routes: a
            # capsule has no registry and --registry is a free string, so a per-registry
            # check alone could be sidestepped by naming another registry. _check_retention
            # below still applies --registry's own window.
            try:
                core.check_deletable(store, capsule_id)
            except core.DeleteBlockedError as exc:
                what = "active legal hold(s)" if exc.code == "legal_hold_active" else exc.code
                # The worm_state_unavailable message already names the file and the reason.
                extra = "" if exc.code == "worm_state_unavailable" else f" {exc.details}"
                console.print(
                    f"[red]Deletion blocked ({what}):[/red] {escape(str(exc))}{escape(extra)}",
                    soft_wrap=True,
                )
                core.audit_index_event(
                    True,
                    _ACTOR,
                    capsule_id,
                    {"code": exc.code, "registry": registry, "via": "nova capsule delete"},
                )
                raise typer.Exit(code=1) from None

            if not core.capsule_exists(store, capsule_id):
                console.print(
                    f"[red]Capsule not found:[/red] {capsule_id} in {store} — nothing deleted.",
                    soft_wrap=True,
                )
                raise typer.Exit(code=1)

            # The retention check uses the age the user typed (0 when omitted); the audit
            # records it as asserted, beside the age the manifest's created_at measures.
            age_source = "user" if age_days is not None else "default"
            asserted_age = age_days if age_days is not None else 0
            computed_age = _computed_age_days(store / capsule_id)
            try:
                policies = _check_retention(registry, store, age_days=asserted_age, force=force)
            except RetentionRefusal as exc:
                console.print(f"[red]Deletion blocked:[/red] {exc}", soft_wrap=True)
                raise typer.Exit(code=1) from None

    except OSError as exc:
        console.print(f"[red]Delete failed:[/red] {escape(str(exc))}", soft_wrap=True)
        raise typer.Exit(code=1) from None

    conn = get_connection()
    try:
        init_schema(conn)
        outcome = core.execute_delete(
            store,
            capsule_id,
            conn,
            actor=_ACTOR,
            # Inside the delete, so a failure that keeps the capsule keeps its rows.
            drop_rows=lambda: drop_derived_rows(capsule_id, store / capsule_id),
        )
    except core.DeleteFailedError as exc:
        console.print(
            f"[red]Delete failed ({exc.code}):[/red] {escape(str(exc))}", soft_wrap=True
        )
        raise typer.Exit(code=1) from None
    finally:
        conn.close()

    if core.capsule_exists(store, capsule_id):  # defensive: never report a non-effect
        console.print(f"[red]Delete failed:[/red] {capsule_id} is still present.")
        raise typer.Exit(code=1)

    for failure in scrub():
        typer.echo(
            f"Warning: deleted, but deleted text may remain in {failure}. "
            "Stop what is using the database and run VACUUM on it.",
            err=True,
        )

    left = not_erased()
    AuditLog(resolve_audit_log_path()).append(
        event_type=AuditEventType.CAPSULE_DELETE,
        actor=_ACTOR,
        resource_id=capsule_id,
        details={
            "registry": registry,
            "age_days": asserted_age,
            "age_source": age_source,
            "computed_age_days": computed_age,
            "force": force,
            "capsule_dir": str(store),
            "retention_policies": policies,
            "residue": outcome.residue,
            **({"not_erased": left} if left else {}),
        },
    )
    console.print(f"[green]Deleted capsule:[/green] {capsule_id} from registry '{registry}'")
    if outcome.residue:
        console.print(
            f"[yellow]Note:[/yellow] the capsule is gone from the store and index; "
            f"leftover bytes at {outcome.residue} are removed by a later delete.",
            soft_wrap=True,
        )
    if left:
        typer.echo(
            f"Warning: deleted, but erasure is incomplete: rows may remain in {', '.join(left)}. "
            "Delete them there yourself.",
            err=True,
        )
        raise typer.Exit(code=4)


@app.command("import-temporal")
def capsule_import_temporal(
    source: Path = typer.Argument(..., help="Exported Temporal event history (JSON file)"),
    capsule_dir: Optional[Path] = typer.Option(  # noqa: UP045
        None,
        "--capsule-dir",
        help="Capsule store root (default: where `nova capture` puts capsules).",
    ),
) -> None:
    """Import a Temporal event history as a run capsule (experimental, offline).

    Payloads and failure messages are kept as keyed digests; the values are
    stored only at NOVA_CAPTURE_LEVEL=forensic or air_gapped. Exit code 2 means
    the history was refused and no capsule was made.
    """
    from novafabric.journal_import.temporal import (
        JournalImportError,
        read_history,
        write_temporal_capsule,
    )

    try:
        history = read_history(source)
    except JournalImportError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=2) from exc
    path, finalized = write_temporal_capsule(
        history, capsule_dir or _nf_paths.default_capsule_dir()
    )
    typer.echo(f"Capsule: {path}")
    typer.echo(
        f"Status: {history.status}; activities: {len(history.activities)}; "
        f"sealed: {'yes' if finalized.sealed else 'no'}"
    )
    if history.status_reasons:
        typer.echo(f"Status reasons: {', '.join(history.status_reasons)}")
    if finalized.unsealed_reason:
        typer.echo(f"warning: not sealed: {finalized.unsealed_reason}", err=True)
