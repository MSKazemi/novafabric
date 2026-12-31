"""``nova capsule delete`` — governed deletion of one local capsule.

Runs the same core as the ``/v0`` and ``nova serve`` delete routes
(:mod:`novafabric.server.capsule_delete`): legal holds always win (``--force``
included), WORM locks and NovaSeal seals refuse, and the capsule directory plus
its runs-cache rows are removed in a recoverable order. Success is printed and
``capsule.delete`` is audited only after the capsule is actually gone.
"""

from __future__ import annotations

import json
import os
import sqlite3
import stat
from contextlib import nullcontext
from pathlib import Path
from typing import TYPE_CHECKING, NoReturn, Optional

import typer
from rich.console import Console

from novafabric import _paths as _nf_paths
from novafabric._capsule_fs import CapsuleRootChangedError
from novafabric._sqlite_util import DatabaseUnusableError, naming_database
from novafabric._storage_full import DELETE_ADVICE, caused_by_full_volume
from novafabric.audit import AuditEventType, AuditLog, resolve_audit_log_path
from novafabric.cli._markup import safe as escape
from novafabric.cli._path_arg import require_local_path

if TYPE_CHECKING:
    from novafabric.server.capsule_delete import DeleteBlockedError

console = Console(emoji=False)
app = typer.Typer(help="Manage capsule retention, deletion, and lifecycle.")

_ACTOR = "cli-user"


def _delete_failed(exc: Exception, what: str = "", *, code: str = "") -> NoReturn:
    """Say why the delete failed, and what to do when the volume is full. Exits 1."""
    label = f"Delete failed ({code}):" if code else "Delete failed:"
    text = f"{what}: {exc}" if what else str(exc)
    console.print(f"[red]{escape(label)}[/red] {escape(text)}", soft_wrap=True)
    if code in ("", "delete_failed") and caused_by_full_volume(exc):
        console.print(DELETE_ADVICE, soft_wrap=True)
    raise typer.Exit(code=1) from None


def _refuse_blocked(exc: DeleteBlockedError, capsule_id: str, registry: str) -> NoReturn:
    """Say and audit why a hold, lock, policy or seal refused the delete. Exits 1."""
    from novafabric.server.capsule_delete import audit_index_event

    what = "active legal hold(s)" if exc.code == "legal_hold_active" else exc.code
    # The worm_state_unavailable message already names the file and the reason.
    extra = "" if exc.code == "worm_state_unavailable" else f" {exc.details}"
    reason = str(exc).removeprefix("Deletion blocked").removeprefix(": ").strip()
    console.print(
        f"[red]Deletion blocked ({escape(what)}):[/red] {escape(reason)}{escape(extra)}",
        soft_wrap=True,
    )
    audit_index_event(
        True,
        _ACTOR,
        capsule_id,
        {"code": exc.code, "registry": registry, "via": "nova capsule delete"},
    )
    raise typer.Exit(code=1) from None


def _computed_age_days(run_dir: Path) -> int | None:
    """:func:`novafabric.server.capsule_delete.computed_age_days`, imported lazily."""
    from novafabric.server.capsule_delete import computed_age_days

    return computed_age_days(run_dir)


@app.command("delete")
def capsule_delete(
    capsule_id: str = typer.Argument(..., help="Capsule ID to delete"),
    registry: str = typer.Option(..., "--registry", "-r", help="Registry name"),
    age_days: Optional[int] = typer.Option(  # noqa: UP045
        None,
        "--age-days",
        help="Age of the capsule in days (default: 0). The retention check uses the "
        "smaller of this and the age computed from the manifest's created_at; the "
        "audit entry records both (age_source says whether the age was typed).",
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
    free disk in proportion to their size. Words of the run can stay in the search
    index; only `nova search --reindex --all` removes them.
    Deletion is refused when: any legal
    hold is active (holds are registry-global, and --force never overrides one);
    a retention binding with legal_hold: true matches the capsule, or cannot be
    read (experimental, --force never overrides it either);
    a WORM lock or NovaSeal seal protects the capsule; a retention policy sets
    deletion_mode=prohibited;
    a configured worm.db or retention-policy.yaml cannot be read
    (worm_state_unavailable / retention_policy_unavailable: fail closed, repair
    the file); or the capsule is inside the longest retention window of any
    registry (the only check --force skips; --registry does not shorten it, and
    the refusal names the registry that holds it). Policies and worm.db are read
    from every registry in $NOVAFABRIC_HOME/registries/, the legacy
    ./.novafabric/registries/ and the capsule store's ../registries/; no worm.db
    anywhere means no local WORM lock is configured.

    The audit entry comes last, so room for it is claimed first: when the audit log
    cannot take one, nothing is deleted. A delete needs a little free space itself,
    so on a volume that is completely full it is refused: make some space first.

    Exit codes: 0 = deleted; 1 = refused, not found, or the delete failed (nothing
    is reported or audited as deleted), or, if the message says so, deleted while
    the audit log then failed: the message holds the entry; 4 = deleted, but the
    erasure is incomplete: a store that is not cleared is configured or present
    (a PostgreSQL metadata store or registry, a non-SQLite lineage backend, NATS
    JetStream, OpenLineage output, spool segments, or a DuckDB or ClickHouse
    evidence store); the warning names each one.

    Scope: single capsule.

    \b
    Examples:
      nova capsule delete <capsule-id> --registry my-registry

      # Skip the retention-window check (holds still win)
      nova capsule delete <capsule-id> --registry my-registry --force
    """
    require_local_path(capsule_dir, "--capsule-dir")
    from novafabric.retention.derived import (
        drop_derived_rows,
        graph_entry,
        not_erased,
        scrub,
        scrub_advice,
    )
    from novafabric.retention.external import ExternalStores
    from novafabric.retention.holds import InvalidRegistryNameError, validate_registry_name
    from novafabric.server import capsule_delete as core
    from novafabric.server import capsule_index

    store = capsule_dir if capsule_dir is not None else _nf_paths.default_capsule_dir()
    try:
        validate_registry_name(registry)
    except InvalidRegistryNameError as exc:
        console.print(f"[red]{escape(exc)}[/red]")
        raise typer.Exit(code=1) from None
    if not core.is_valid_run_id(capsule_id):
        console.print(f"[red]Invalid capsule id: {escape(repr(capsule_id))}[/red]")
        raise typer.Exit(code=1)

    # A delete that was killed left the capsule aside; it is back for the checks
    # below, so that they apply to it, and moved aside again if one refuses.
    place = store / capsule_id
    try:
        with core.interrupted_delete_restored(store, capsule_id):
            # Only a real directory is held, checked and deleted; anything else at the name is
            # refused below.
            try:
                real_dir = stat.S_ISDIR(os.lstat(place).st_mode)
            except OSError:  # nothing unheld is deleted, and the checks below say why
                real_dir = False
            with core.held_for_delete(place) if real_dir else nullcontext(None) as identity:
                # Holds always win — every registry, --force included (ADR-0206 D2) — then WORM,
                # deletion_mode: prohibited in ANY registry, and seals. Checked before existence
                # so a held id is reported as held. Registry-global like the server routes: a
                # capsule has no registry and --registry is a free string, so a per-registry
                # check alone could be sidestepped by naming another registry. The retention
                # window below is registry-global for the same reason.
                try:
                    core.check_deletable(store, capsule_id, retention_window=False)
                except core.DeleteBlockedError as exc:
                    _refuse_blocked(exc, capsule_id, registry)

                if identity is None or not core.capsule_exists(store, capsule_id):
                    if os.path.islink(place) and core.capsule_exists(store, capsule_id):
                        console.print(
                            f"[red]Not deleted:[/red] {escape(place)} is a symbolic link; "
                            "it is not followed.",
                            soft_wrap=True,
                        )
                        raise typer.Exit(code=1)
                    if os.path.lexists(store / capsule_id):
                        # The retention sweep counts it as a capsule that cannot be read.
                        console.print(
                            f"[red]Capsule not readable:[/red] {escape(store / capsule_id)} "
                            "is there, but has no capsule.yaml that can be read — nothing deleted.",
                            soft_wrap=True,
                        )
                        raise typer.Exit(code=1)
                    console.print(
                        f"[red]Capsule not found:[/red] {escape(capsule_id)} in {escape(store)} "
                        "— nothing deleted.",
                        soft_wrap=True,
                    )
                    raise typer.Exit(code=1)

                # The retention check uses the smaller of the typed age (0 when omitted) and
                # the age the manifest's created_at measures, so a typed number can only
                # tighten it; an unmeasurable age counts as 0. The audit records both.
                age_source = "user" if age_days is not None else "default"
                asserted_age = age_days if age_days is not None else 0
                computed_age = _computed_age_days(store / capsule_id)
                try:
                    found = core.registry_policies(store)
                    if not force:
                        core.check_retention_window(
                            store,
                            capsule_id,
                            found,
                            # None: unmeasurable, which the check reports and counts as 0.
                            age_days=(
                                None if computed_age is None else min(asserted_age, computed_age)
                            ),
                        )
                except core.DeleteBlockedError as exc:
                    hint = ""
                    if exc.code == "retention_window_active":
                        # The message's "days elapsed" is this smaller age, not the capsule's own.
                        hint = (
                            " The age used is the smaller of --age-days (not given = 0) and the "
                            "manifest age. --force skips this check."
                        )
                    console.print(
                        "[red]Deletion blocked:[/red] "
                        f"{escape(str(exc).removeprefix('Deletion blocked: '))}{escape(hint)}",
                        soft_wrap=True,
                    )
                    core.audit_index_event(
                        True,
                        _ACTOR,
                        capsule_id,
                        {
                            "code": exc.code,
                            "registry": registry,
                            "via": "nova capsule delete",
                            "age_days": asserted_age,
                            "age_source": age_source,
                            "computed_age_days": computed_age,
                        },
                    )
                    raise typer.Exit(code=1) from None
                policies = [str(path) for path, _ in found]
                graph = graph_entry(place)  # before the delete moves it

    except CapsuleRootChangedError:
        console.print(
            f"[red]Not deleted:[/red] {escape(capsule_id)} changed while it was checked. "
            "Run the command again.",
            soft_wrap=True,
        )
        core.audit_index_event(
            True,
            _ACTOR,
            capsule_id,
            {"code": "run_changed", "registry": registry, "via": "nova capsule delete"},
        )
        raise typer.Exit(code=1) from None
    except OSError as exc:
        _delete_failed(exc)

    audit_path = resolve_audit_log_path()
    kept: list[str] = []  # local stores that keep rows of the run
    external = ExternalStores(actor=_ACTOR)
    try:
        # Only the runs index is made here, as in the server routes: the whole registry
        # schema would need room of its own on a volume that is nearly full.
        with naming_database(_nf_paths.registry_db_path()):
            conn = capsule_index.open_index(None)
    except DatabaseUnusableError:
        raise  # main reports it, with the file
    except (OSError, sqlite3.Error) as exc:
        _delete_failed(exc, "nothing was deleted: the registry database cannot be opened")
    try:
        outcome = core.execute_delete(
            store,
            capsule_id,
            conn,
            actor=_ACTOR,
            # Inside the delete, so a failure that keeps the capsule keeps its rows.
            drop_rows=lambda: drop_derived_rows(
                capsule_id, store / capsule_id, graph=graph, left=kept, external=external
            ),
            audit_path=audit_path,
            identity=identity,
        )
    except core.DeleteBlockedError as exc:  # a hold placed since the checks above
        _refuse_blocked(exc, capsule_id, registry)
    except core.DeleteFailedError as exc:
        _delete_failed(exc, code=exc.code)
    finally:
        conn.close()

    if core.capsule_exists(store, capsule_id):  # defensive: never report a non-effect
        console.print(f"[red]Delete failed:[/red] {escape(capsule_id)} is still present.")
        raise typer.Exit(code=1)

    try:
        external.purge([capsule_id])  # only now: nothing restores the capsule any more
    except KeyboardInterrupt:
        # The delete stands: record it, and name the stores that were not reached.
        typer.echo("Interrupted: the capsule is deleted; finishing the record.", err=True)

    for failure in scrub():
        typer.echo(
            f"Warning: deleted, but deleted text may remain in {failure}. "
            f"Stop what is using the database, then {scrub_advice(failure)}.",
            err=True,
        )

    left = not_erased(
        kept=[*kept, *external.found(capsule_id)], cleared=external.cleared(capsule_id)
    )
    details = {
        "registry": registry,
        "age_days": asserted_age,
        "age_source": age_source,
        "computed_age_days": computed_age,
        "force": force,
        "capsule_dir": str(store),
        "retention_policies": policies,
        "residue": outcome.residue,
        **({"not_erased": left} if left else {}),
    }
    event = AuditEventType.CAPSULE_DELETE
    try:
        AuditLog(audit_path).append(
            event_type=event, actor=_ACTOR, resource_id=capsule_id, details=details
        )
    except Exception as exc:  # noqa: BLE001 - the room was taken since, say: never drop it silently
        record = {
            "event_type": event.value,
            "resource_id": capsule_id,
            "actor": _ACTOR,
            "details": details,
        }
        typer.echo(
            f"Error: {capsule_id} is deleted, but the audit log {audit_path} did not take "
            f"the entry: {exc}. Keep this record of it: {json.dumps(record, default=str)}",
            err=True,
        )
        raise typer.Exit(code=1) from None
    console.print(
        f"[green]Deleted capsule:[/green] {escape(capsule_id)} from registry "
        f"'{escape(registry)}'"
    )
    if outcome.residue:
        console.print(
            f"[yellow]Note:[/yellow] the capsule is gone from the store and index; "
            f"leftover bytes at {escape(outcome.residue)} are removed by a later delete.",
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
    require_local_path(capsule_dir, "--capsule-dir")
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
