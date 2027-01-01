"""CLI command: ``nova migrate-schema``.

Batch migration of capsule directories from schema_version < 1.0.0 to 1.0.0.

Walk every capsule directory under --capsule-dir, inspect the manifest, and
apply any needed schema upgrades:

  - Add ``schema_version: "1.0.0"`` when absent or less than 1.0.0.
  - Rename ``event_log.jsonl`` → ``model-calls.jsonl`` (legacy v0 file name).
  - Add ``format_version: "1"`` to capsule metadata when absent.

A sealed capsule, and one under a legal hold or WORM lock, is never changed in place;
one that needs migrating fails.

Exit codes
----------
0 — all capsules migrated (or already at v1, nothing to do)
1 — one or more capsule migrations failed
"""

from __future__ import annotations

import json
import os
import stat
from contextlib import ExitStack
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, List, Optional

import typer
from rich.console import Console
from rich.table import Table

from novafabric import _paths as _nf_paths
from novafabric._capsule_fs import (
    CapsuleEntryError,
    find_capsule_links,
    open_capsule_file,
    read_capsule_manifest_member,
    replace_capsule_file,
    sha256_required_capsule_file,
)
from novafabric._command_line import gap, nova_command
from novafabric._safe_path import atomic_write_bytes, fsync_dir, is_reserved_store_name
from novafabric.audit._rewrite import (
    RewriteNotRecordableError,
    RewriteUnrecordedError,
    recorded_rewrite,
)
from novafabric.capsule._manifest_write import is_sealed
from novafabric.cli._markup import safe as escape
from novafabric.cli._path_arg import require_directory

if TYPE_CHECKING:
    from novafabric.retention.holds import HoldLocations

console = Console(emoji=False)

# The sentinel version that triggers migration.
_V1 = "1.0.0"

# Legacy file that must be renamed to model-calls.jsonl.
_LEGACY_EVENT_LOG = "event_log.jsonl"
_MODEL_CALLS = "model-calls.jsonl"


# ---------------------------------------------------------------------------
# Internal data classes
# ---------------------------------------------------------------------------


@dataclass
class _CapsuleResult:
    capsule_id: str
    old_version: str
    action: str
    result: str
    failed: bool = False


@dataclass
class _MigrationReport:
    results: List[_CapsuleResult] = field(default_factory=list)

    @property
    def any_failed(self) -> bool:
        return any(r.failed for r in self.results)

    @property
    def migrated_count(self) -> int:
        # A failed capsule is not migrated (review cli-b-21: one failure read
        # "Migrated: 1 … Failed: 1").
        return sum(1 for r in self.results if r.action != "skip" and not r.failed)

    @property
    def skipped_count(self) -> int:
        return sum(1 for r in self.results if r.action == "skip")


# ---------------------------------------------------------------------------
# Core migration logic (no typer dependency — testable in isolation)
# ---------------------------------------------------------------------------


def _is_v0(schema_version: Optional[str]) -> bool:
    """Return True when *schema_version* is absent or below 1.0.0."""
    if not schema_version:
        return True
    try:
        major = int(str(schema_version).split(".")[0])
        return major < 1
    except (ValueError, IndexError):
        return True


def _kept_as_it_is(capsule_dir: Path, locations: HoldLocations | None) -> str | None:
    """Why a legal hold or WORM lock forbids changing the capsule, or ``None``."""
    from novafabric.server.capsule_delete import (  # noqa: PLC0415 - heavy
        DeleteBlockedError,
        check_rewritable,
    )

    try:
        check_rewritable(capsule_dir, locations=locations)
    except DeleteBlockedError as exc:
        return str(exc)
    return None


def _back_up(capsule_dir: Path, name: str, backup_name: str) -> None:
    """Copy capsule file *name* to *backup_name*, keeping its mode and times."""
    with open_capsule_file(capsule_dir, name, operation="nova migrate-schema") as source:
        st = os.fstat(source.fileno())
        replace_capsule_file(
            capsule_dir,
            backup_name,
            iter(lambda: source.read(1 << 20), b""),
            operation="nova migrate-schema",
            file_mode=stat.S_IMODE(st.st_mode),
        )
    times = (st.st_atime_ns, st.st_mtime_ns)
    os.utime(capsule_dir / backup_name, ns=times, follow_symlinks=False)


def migrate_capsule(
    capsule_dir: Path,
    *,
    dry_run: bool,
    backup: bool,
    locations: HoldLocations | None = None,
) -> _CapsuleResult:
    """Migrate a single capsule directory in-place.

    *locations* is where to look for legal holds and WORM locks; without it the
    configured store and the place of *capsule_dir* are searched.

    Returns a :class:`_CapsuleResult` describing what happened.
    Never raises — errors are captured into the result.
    """
    capsule_id = capsule_dir.name
    manifest_path = capsule_dir / "manifest.json"

    # ── Never through a link ──────────────────────────────────────────────
    # A linked manifest.json / legacy event log would be read through, copied
    # into a real .bak file (laundering the target into the capsule) and then
    # overwritten in place: refuse the capsule instead.
    links = find_capsule_links(capsule_dir)
    if links:
        return _CapsuleResult(
            capsule_id=capsule_id,
            old_version="—",
            action="error",
            result=f"capsule holds symlink(s), never followed: {', '.join(links[:5])}",
            failed=True,
        )

    # ── Read manifest ─────────────────────────────────────────────────────
    if not manifest_path.exists():
        return _CapsuleResult(
            capsule_id=capsule_id,
            old_version="—",
            action="skip",
            result="no manifest.json",
        )

    try:
        manifest = json.loads(
            read_capsule_manifest_member(manifest_path, operation="nova migrate-schema")
        )
    except (OSError, ValueError, RecursionError, CapsuleEntryError) as exc:
        # ValueError covers bad JSON and non-UTF-8 bytes.
        return _CapsuleResult(
            capsule_id=capsule_id,
            old_version="—",
            action="error",
            result=f"unreadable or invalid JSON: {exc}",
            failed=True,
        )

    if not isinstance(manifest, dict):
        # One bad capsule is one failed result, never an exception that aborts
        # the batch (review cli-b-16).
        return _CapsuleResult(
            capsule_id=capsule_id,
            old_version="—",
            action="error",
            result=f"manifest.json is a JSON {type(manifest).__name__}, not an object",
            failed=True,
        )

    schema_version: Optional[str] = manifest.get("schema_version")

    legacy_path = capsule_dir / _LEGACY_EVENT_LOG
    model_calls_path = capsule_dir / _MODEL_CALLS
    rename_event_log = legacy_path.exists() and not model_calls_path.exists()

    # ── Already at v1: skip ───────────────────────────────────────────────
    # Unless it still holds the legacy log: an earlier run could write the
    # manifest and then fail to rename. A sealed capsule is not touched.
    is_v0 = _is_v0(schema_version)
    if not is_v0 and (not rename_event_log or is_sealed(capsule_dir)):
        return _CapsuleResult(
            capsule_id=capsule_id,
            old_version=schema_version or "—",
            action="skip",
            result="already v1",
        )

    old_version: str = schema_version or "(absent)"

    # Any rewrite or rename here would change files the seal covers.
    if is_sealed(capsule_dir):
        advice = "sealed capsule, not changed in place"
        if (capsule_dir / "capsule.yaml").exists():
            copy = nova_command("nova migrate", capsule_dir, options=[("-o", gap("new-dir"))])
            advice += f"; run `{copy}` to write a migrated copy"
        return _CapsuleResult(
            capsule_id=capsule_id,
            old_version=old_version,
            action="skip" if dry_run else "error",
            result=advice,
            failed=not dry_run,
        )
    actions_taken: list[str] = []

    # ── Plan changes ──────────────────────────────────────────────────────
    manifest_changed = False
    new_manifest = dict(manifest)

    # 1. Add/update schema_version
    if is_v0:
        new_manifest["schema_version"] = _V1
        manifest_changed = True
        actions_taken.append("schema_version→1.0.0")

    # 2. Add format_version to metadata block if absent
    if is_v0:
        if "metadata" in new_manifest and isinstance(new_manifest["metadata"], dict):
            if "format_version" not in new_manifest["metadata"]:
                new_manifest["metadata"]["format_version"] = "1"
                manifest_changed = True
                actions_taken.append("metadata.format_version→1")
        elif "format_version" not in new_manifest:
            new_manifest["format_version"] = "1"
            manifest_changed = True
            actions_taken.append("format_version→1")

    # 3. Check for legacy event_log.jsonl
    if rename_event_log:
        actions_taken.append(f"{_LEGACY_EVENT_LOG}→{_MODEL_CALLS}")

    if not actions_taken:
        return _CapsuleResult(
            capsule_id=capsule_id,
            old_version=old_version,
            action="skip",
            result="nothing to migrate",
        )

    action_summary = ", ".join(actions_taken)

    # ── Holds and WORM locks keep the bytes as they are, --backup or not ───
    kept = _kept_as_it_is(capsule_dir, locations)
    if kept is not None:
        return _CapsuleResult(
            capsule_id=capsule_id,
            old_version=old_version,
            action="skip" if dry_run else "error",
            result=f"not changed: {kept}",
            failed=not dry_run,
        )

    # ── Dry run: report without touching files ────────────────────────────
    if dry_run:
        return _CapsuleResult(
            capsule_id=capsule_id,
            old_version=old_version,
            action=f"[dry-run] {action_summary}",
            result="would migrate",
        )

    # ── Apply changes ─────────────────────────────────────────────────────
    # The manifest goes last: its new schema_version makes a re-run skip the
    # capsule, so it is written only once everything else is done.
    from novafabric.server.capsule_delete import (  # noqa: PLC0415 - heavy
        DeleteBlockedError,
        rewrite_guard,
    )

    try:
        with (
            recorded_rewrite(
                capsule_dir, command="nova migrate-schema", actor="cli-user"
            ) as entry,
            ExitStack() as held,
        ):
            # A hold may have been placed since the check above: it is read again,
            # and none is placed until the last write.
            held.enter_context(rewrite_guard(capsule_dir, locations=locations))
            entry["changes"] = actions_taken
            entry["backup"] = backup
            entry["replaced_manifest_sha256"] = sha256_required_capsule_file(
                capsule_dir,
                manifest_path.name,
                operation="nova migrate-schema",
            )
            if rename_event_log:
                if backup:
                    backup_name = legacy_path.with_suffix(".jsonl.v0.bak").name
                    _back_up(capsule_dir, legacy_path.name, backup_name)
                legacy_path.rename(model_calls_path)
                fsync_dir(capsule_dir)

            if manifest_changed:
                if backup:
                    _back_up(
                        capsule_dir,
                        manifest_path.name,
                        manifest_path.with_suffix(".json.v0.bak").name,
                    )
                # Atomic and durable: an in-place write_text could leave a torn manifest.
                atomic_write_bytes(
                    manifest_path,
                    json.dumps(new_manifest, indent=2, ensure_ascii=False).encode("utf-8"),
                    mode=stat.S_IMODE(os.lstat(manifest_path).st_mode),
                )

    except DeleteBlockedError as exc:
        return _CapsuleResult(
            capsule_id=capsule_id,
            old_version=old_version,
            action="error",
            result=f"not changed: {exc}",
            failed=True,
        )
    except (
        OSError,
        CapsuleEntryError,
        RewriteNotRecordableError,
        RewriteUnrecordedError,
    ) as exc:
        return _CapsuleResult(
            capsule_id=capsule_id,
            old_version=old_version,
            action=action_summary,
            result=f"error: {exc}",
            failed=True,
        )

    return _CapsuleResult(
        capsule_id=capsule_id,
        old_version=old_version,
        action=action_summary,
        result="migrated",
    )


def migrate_capsule_dir(
    capsule_dir: Path,
    *,
    dry_run: bool,
    backup: bool,
) -> _MigrationReport:
    """Walk *capsule_dir* and migrate every capsule sub-directory found."""
    from novafabric.retention.holds import HoldLocations  # noqa: PLC0415

    report = _MigrationReport()

    if not capsule_dir.exists():
        return report  # nothing to migrate

    # One for the batch: it notices a hold location that goes away meanwhile.
    locations = HoldLocations(_nf_paths.default_capsule_dir(), capsule_dir)
    for entry in sorted(capsule_dir.iterdir()):
        if entry.is_dir() and not is_reserved_store_name(entry.name):
            result = migrate_capsule(
                entry, dry_run=dry_run, backup=backup, locations=locations
            )
            report.results.append(result)

    return report


# ---------------------------------------------------------------------------
# CLI entrypoint
# ---------------------------------------------------------------------------


def migrate_schema_cmd(
    capsule_dir: Annotated[
        Path | None,
        typer.Option(
            "--capsule-dir",
            help=(
                "Root directory that contains one sub-directory per capsule. "
                "Default: where `nova capture` writes — $NOVAFABRIC_CAPSULE_DIR, "
                "else $NOVAFABRIC_HOME/capsules/ (~/.novafabric/capsules/ when "
                "NOVAFABRIC_HOME is unset)."
            ),
            show_default=False,
        ),
    ] = None,
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run",
            help="Show what would change without writing any files.",
        ),
    ] = False,
    backup: Annotated[
        bool,
        typer.Option(
            "--backup",
            help=(
                "Copy original files to <file>.v0.bak before overwriting. "
                "Allows manual rollback."
            ),
        ),
    ] = False,
) -> None:
    """Batch-upgrade capsule directories from schema v0 to the current format.

    Sets schema_version, renames event_log.jsonl, and adds format_version.
    Use --dry-run to preview changes before applying them. Use --backup to
    preserve originals.

    A sealed capsule, and one under a legal hold or WORM lock, is never changed
    in place: one that needs migrating is reported as failed (a dry run lists it
    as skipped). A matching retention binding with legal_hold: true counts as a hold.

    Scope: a directory of capsules.

    \b
    Examples:
      # Preview changes without applying them
      nova migrate-schema --dry-run --capsule-dir capsules/

      # Apply with backup copies preserved
      nova migrate-schema --backup --capsule-dir capsules/
    """
    require_directory(capsule_dir, "--capsule-dir", must_exist=True)
    if capsule_dir is None:
        capsule_dir = _nf_paths.default_capsule_dir()
    if dry_run:
        console.print(
            f"[bold yellow]Dry run[/bold yellow] — reading from "
            f"[cyan]{escape(str(capsule_dir))}[/cyan] (no files will be changed)"
        )
    else:
        console.print(
            f"[bold]Migrating capsules[/bold] in [cyan]{escape(str(capsule_dir))}[/cyan]"
            + (" [yellow](--backup enabled)[/yellow]" if backup else "")
        )

    report = migrate_capsule_dir(capsule_dir, dry_run=dry_run, backup=backup)

    if not report.results:
        console.print("[dim]No capsule directories found — nothing to do.[/dim]")
        raise typer.Exit(code=0)

    _print_report(report)

    # Summary line
    console.print()
    if dry_run:
        console.print(
            f"[yellow]Dry run complete.[/yellow] "
            f"{escape(report.migrated_count)} capsule(s) would be migrated, "
            f"{escape(report.skipped_count)} skipped."
        )
    else:
        _fail_color = "red" if report.any_failed else "green"
        _failed_count = sum(1 for r in report.results if r.failed)
        console.print(
            f"Migrated: [bold green]{escape(report.migrated_count)}[/bold green]  "
            f"Skipped: [dim]{escape(report.skipped_count)}[/dim]  "
            f"Failed: [bold {escape(_fail_color)}]{escape(_failed_count)}[/bold "
            f"{escape(_fail_color)}]"
        )

    raise typer.Exit(code=1 if report.any_failed else 0)


# ---------------------------------------------------------------------------
# Display helpers
# ---------------------------------------------------------------------------


def _print_report(report: _MigrationReport) -> None:
    tbl = Table(show_header=True, header_style="bold")
    tbl.add_column("Capsule ID")
    tbl.add_column("Old version")
    tbl.add_column("Action")
    tbl.add_column("Result")

    for r in report.results:
        result_style = "red" if r.failed else ("dim" if r.action == "skip" else "green")
        # Names and versions come from the capsule, so none of them is markup. The
        # version is whatever the manifest holds, which need not be a string.
        tbl.add_row(
            escape(r.capsule_id),
            escape(str(r.old_version)),
            escape(r.action),
            f"[{result_style}]{escape(r.result)}[/{result_style}]",
        )

    console.print()
    console.print(tbl)
