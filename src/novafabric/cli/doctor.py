from __future__ import annotations

from pathlib import Path
from typing import Annotated, Optional

import typer
from rich.console import Console
from rich.table import Table

from novafabric._command_line import nova_command
from novafabric._oneline import printable
from novafabric._paths import seal_data_dir, seal_fallback_data_dirs
from novafabric.capsule.env_contract import SchedulerEnvDiagnosis, diagnose_scheduler_env
from novafabric.cli._extras import (
    declared_extras,
    extra_requirements,
    install_command,
    missing_requirements,
)
from novafabric.cli._markup import safe as escape
from novafabric.cli._path_arg import non_empty_path, require_local_path, require_text
from novafabric.promote.state_migration import uncopied_capsules
from novafabric.storage import StorageInfo, get_backend

console = Console(emoji=False)

#: Where each failing check's symptom → check → fix table lives, as a path in
#: the source tree. ``docs/`` is not in the wheel, so the pointer also gives the
#: page's online copy, built from the ``Repository`` URL in the installed
#: package metadata (no host is written here).
TROUBLESHOOTING_DOC = "docs/ops/troubleshooting.md"


def troubleshooting_url() -> str | None:
    """The online copy of :data:`TROUBLESHOOTING_DOC`, or None without metadata.

    Read from the installed distribution's ``Project-URL: Repository, …`` entry,
    the same source ``pip show`` and PyPI use, so the host is never hardcoded.
    Nothing is fetched: this only builds the text to print.
    """
    from importlib import metadata as importlib_metadata

    try:
        entries = importlib_metadata.metadata("novafabric").get_all("Project-URL") or []
    except importlib_metadata.PackageNotFoundError:
        return None
    for entry in entries:
        label, _, url = entry.partition(",")
        url = url.strip().rstrip("/")
        if label.strip().lower() == "repository" and url.startswith("https://"):
            return f"{url}/blob/main/{TROUBLESHOOTING_DOC}"
    return None


def doctor_cmd(
    ctx: typer.Context,
    check_storage: Annotated[
        bool,
        typer.Option(
            "--check-storage",
            help=(
                "Report backend name, schema version, migration status, "
                "and row counts per table (ADR-0016). Read-only: creates no "
                "directory, database, or WAL/SHM file; a missing SQLite "
                "database is reported as 'would be created on first use'."
            ),
        ),
    ] = False,
    check_scheduler: Annotated[
        bool,
        typer.Option(
            "--check-scheduler",
            help=(
                "Detect a scheduler-vs-NOVAFABRIC_*-env-var mismatch, e.g. a "
                "Slurm site's --export=NONE policy silently dropping capture "
                "identity (OQ-06, PAR-ADR-003)."
            ),
        ),
    ] = False,
    check_tokens: Annotated[
        bool,
        typer.Option(
            "--check-tokens",
            help=(
                "Audit serve tokens whose secret is still stored in cleartext "
                "(pre-ADR-0252 records). Exits non-zero if any are found, "
                "or if the token store cannot be read."
            ),
        ),
    ] = False,
    check_extras: Annotated[
        bool,
        typer.Option(
            "--check-extras",
            help=(
                "Report which optional extras are fully installed and name the "
                "exact command to install any that are not."
            ),
        ),
    ] = False,
    check_server: Annotated[
        bool,
        typer.Option(
            "--check-server",
            help=(
                "Read-only preflight for a `nova server start` deployment: config, "
                "data and capsule dirs, secret-file modes, database reachability and "
                "migration head, listen port, TLS, auth token, audit log, seal key, "
                "API keys naming a workspace while binding is off. "
                "Each check prints PASS/FAIL/WARN/SKIP with a one-line fix; exits 1 "
                "on any FAIL. Writes nothing and never binds a port."
            ),
        ),
    ] = False,
    check_cves: Annotated[
        bool,
        typer.Option(
            "--check-cves",
            help=(
                "Compare the installed packages with an offline advisory snapshot "
                "(ADR-0249 D4) and report any with known advisories, as of the "
                "snapshot's date. Never goes online; needs --advisory-snapshot. "
                "Exits 1 when an installed package has an advisory."
            ),
        ),
    ] = False,
    recover: Annotated[
        bool,
        typer.Option(
            "--recover",
            help=(
                "Redact the streams of a capture that was killed before it finished; where "
                "maskers apply, withhold its files instead. "
                "A run that is still alive is never touched; a raw file is replaced only "
                "by a redacted one already written to disk, and any failure keeps the raw "
                "file and is reported. A legal hold or WORM lock keeps the capsule as it is. "
                "Exits 1 if any capsule could not be recovered."
            ),
        ),
    ] = False,
    capsules: Annotated[
        Optional[Path],
        typer.Option(
            "--capsules",
            help="Capsule store for --recover (default: the configured capsule directory).",
            show_default=False,
            file_okay=False,
            parser=non_empty_path,
        ),
    ] = None,
    legacy: Annotated[
        bool,
        typer.Option(
            "--legacy",
            help=(
                "With --recover: also recover a capsule whose run cannot be proved dead "
                "(no lock file, as an older nova left it; or a workload that ran in a "
                "container, pod or batch job). Only when you know nothing is still writing."
            ),
        ),
    ] = False,
    advisory_snapshot: Annotated[
        Optional[Path],
        typer.Option(
            "--advisory-snapshot",
            help=(
                "Advisory snapshot for --check-cves, written on a connected machine "
                "by scripts/build_advisory_snapshot.py (in a source checkout, not in "
                "the installed package)."
            ),
            envvar="NOVAFABRIC_ADVISORY_SNAPSHOT",
            show_default=False,
        ),
    ] = None,
    troubleshoot: Annotated[
        bool,
        typer.Option(
            "--troubleshoot",
            help=(
                "Guided offline check (experimental): storage, the serve extra, a local "
                "`nova serve` on its default port and the seal config, each with what is "
                "known and the next step. Prints no paths, values or error text. "
                "Exits 1 on any FAILED."
            ),
        ),
    ] = False,
    server_config: Annotated[
        Optional[Path],
        typer.Option(
            "--server-config",
            help=(
                "Server YAML config for --check-server (default "
                "~/.config/novafabric/server.yaml, the same file `nova server start` "
                "reads). A named file that does not exist is a FAIL."
            ),
            show_default=False,
            dir_okay=False,
        ),
    ] = None,
    db_path: Annotated[
        Optional[Path],
        typer.Option(
            "--db-path",
            help="Path to the SQLite DB (overrides NOVAFABRIC_DB_PATH).",
            show_default=False,
        ),
    ] = None,
    backend: Annotated[
        Optional[str],
        typer.Option(
            "--backend",
            help="Backend to inspect: sqlite (default) or postgres.",
            show_default=False,
        ),
    ] = None,
    postgres_dsn: Annotated[
        Optional[str],
        typer.Option(
            "--postgres-dsn",
            help="Postgres DSN (overrides NOVAFABRIC_POSTGRES_DSN).",
            show_default=False,
            envvar="NOVAFABRIC_POSTGRES_DSN",
        ),
    ] = None,
) -> None:
    """Run diagnostic checks on the installation.

    Reports directory structure, key presence, database health, schema
    version, and storage backend status.

    Scope: global (checks the whole installation).

    \b
    Examples:
      # Basic health check
      nova doctor

      # Something is wrong and you do not know where to look
      nova doctor --troubleshoot

      # Which optional extras are installed, and how to install the rest
      nova doctor --check-extras

      # Include storage backend checks
      nova doctor --check-storage

      # Detect a scheduler/env-var contract mismatch (OQ-06)
      nova doctor --check-scheduler

      # Check a specific database path
      nova doctor --check-storage --db-path ~/custom/novafabric.db

      # Known advisories for what is installed, from an offline snapshot
      nova doctor --check-cves --advisory-snapshot osv-snapshot.json

      # Read-only preflight before `nova server start`
      nova doctor --check-server --server-config /etc/novafabric/server.yaml
    """
    require_local_path(db_path, "--db-path")
    # By name: typer vendors its own click, whose ParameterSource is not click's.
    source = ctx.get_parameter_source("advisory_snapshot")
    given = source is not None and source.name == "COMMANDLINE"
    if given and not check_cves:  # the env var alone stays harmless for other checks
        raise typer.BadParameter(
            "--advisory-snapshot is only read by --check-cves", param_hint="--advisory-snapshot"
        )
    # An option whose check was not asked for was ignored, so a wrong path exited 0.
    for name, flag, asked, needs in (
        ("db_path", "--db-path", check_storage, "--check-storage"),
        ("backend", "--backend", check_storage, "--check-storage"),
        ("postgres_dsn", "--postgres-dsn", check_storage, "--check-storage"),
        ("capsules", "--capsules", recover, "--recover"),
        ("legacy", "--legacy", recover, "--recover"),
        ("server_config", "--server-config", check_server, "--check-server"),
    ):
        source = ctx.get_parameter_source(name)
        if source is None or source.name != "COMMANDLINE":
            continue
        if not asked:
            raise typer.BadParameter(f"{flag} is only read by {needs}", param_hint=flag)
        # "" was read as "use the default", so an unset variable reported another store.
        if isinstance(value := ctx.params.get(name), str):
            require_text(value, flag)
    if capsules is not None and not capsules.is_dir():
        raise typer.BadParameter(f"{capsules} is not a directory", param_hint="--capsules")
    # Always reported, before the hint below returns: a proposal stranded in the other
    # state location is exactly what a plain `nova doctor` should surface.
    _print_other_state_root_report()
    if not troubleshoot:  # that report has the same finding
        _print_knowledge_graph_report()
    if not any(
        (
            check_storage, check_scheduler, check_extras, check_tokens, check_server,
            check_cves, recover, troubleshoot,
        )
    ):
        console.print(
            "[yellow]Hint:[/yellow] pass [bold]--check-extras[/bold] to see which "
            "optional extras are installed, [bold]--check-storage[/bold] to inspect "
            "the storage backend, [bold]--check-scheduler[/bold] to detect a "
            "scheduler/env-var contract mismatch, [bold]--check-tokens[/bold] "
            "to audit serve tokens still stored in cleartext, "
            "[bold]--check-cves[/bold] to check installed packages against an offline "
            "advisory snapshot, or "
            "[bold]--check-server[/bold] for a read-only server deployment preflight. "
            "Not sure where to start: [bold]--troubleshoot[/bold]."
        )
        return

    failed = False
    if troubleshoot and not _print_troubleshooting():
        failed = True

    if recover and not _print_recovery(capsules, legacy=legacy):
        failed = True
    if check_server and not _print_server_preflight(server_config):
        failed = True

    if check_extras:
        _print_extras_report()

    if check_cves and not _print_cve_report(advisory_snapshot):
        failed = True

    if check_storage:
        try:
            storage = get_backend(
                backend=backend,
                db_path=db_path,
                postgres_dsn=postgres_dsn,
            )
            info = storage.info()
        except Exception as exc:  # noqa: BLE001
            console.print(f"[red]Error:[/red] {escape(str(exc))}")
            _print_troubleshooting_pointer("Postgres DSN errors", "Missing optional extras")
            raise typer.Exit(1) from exc

        _print_storage_report(info)

    if check_scheduler:
        diagnosis = diagnose_scheduler_env()
        _print_scheduler_report(diagnosis)
        if not diagnosis.ok:
            failed = True

    # Legacy cleartext serve tokens (ADR-0252). Always reported, because an
    # operator who does not already know these exist is exactly the operator who
    # will not think to pass a flag asking about them. Only an explicit
    # --check-tokens makes it affect the exit code, so no existing invocation
    # changes its result.
    legacy_tokens = _print_legacy_token_report(explicit=check_tokens)
    # None means the store could not be read: not a pass.
    if check_tokens and legacy_tokens != 0:
        failed = True

    if failed:
        _print_troubleshooting_pointer()
        raise typer.Exit(1)


def _print_troubleshooting() -> bool:
    """Print the --troubleshoot report; True when no check FAILED."""
    from novafabric.cli._troubleshoot import State, run_checks

    findings = run_checks()
    console.print()
    console.print("[bold]Troubleshooting[/bold] [dim](offline, read-only)[/dim]")
    for finding in findings:
        console.print(
            f"{finding.state.value:<8} {finding.topic}: {finding.known}",
            markup=False, highlight=False, soft_wrap=True,
        )
        if finding.next_step:
            console.print(
                f"         next: {finding.next_step}",
                markup=False, highlight=False, soft_wrap=True,
            )
    console.print(
        "Still stuck? nova support-bundle --dry-run lists what a support bundle would hold.",
        markup=False, highlight=False, soft_wrap=True,
    )
    return all(finding.state is not State.FAILED for finding in findings)


def _print_recovery(capsules: Optional[Path], *, legacy: bool) -> bool:
    """Run ``--recover``; False if any capsule could not be recovered."""
    from novafabric._capsule_incomplete import unfinished_call_text
    from novafabric._paths import default_capsule_dir
    from novafabric.capture.recover import recover_capsules, unreadable_capsules

    store = capsules if capsules is not None else default_capsule_dir()
    try:
        unreadable = unreadable_capsules(store)
    except OSError as exc:
        if isinstance(exc, FileNotFoundError) and not store.is_symlink():
            console.print(
                f"recover: there is no capsule store at {store}, so nothing needs recovery.",
                markup=False, soft_wrap=True,
            )
            return True
        console.print(
            f"recover failed: the capsule store {store} cannot be read "
            f"({exc.strerror or type(exc).__name__}); nothing was checked.",
            style="red", markup=False, soft_wrap=True,
        )
        return False
    for name in unreadable:
        console.print(
            f"recover failed {name}: its directory cannot be read, so it was not checked",
            style="red", markup=False, soft_wrap=True,
        )
    ok = not unreadable
    outcomes = recover_capsules(store, legacy=legacy)
    if not outcomes and ok:
        console.print("recover: no unfinished capsule needs recovery.", style="green", markup=False)
    for outcome in outcomes:
        # Names on disk: a terminal may not take them, and the outcomes after it must be shown.
        run = printable(outcome.run_id)
        detail = f": {printable(outcome.detail)}" if outcome.detail else ""
        if outcome.status == "failed":
            ok = False
            fate = "the raw files were kept"
            if outcome.withheld:  # ``detail`` names any that could not be
                fate = f"the {'other ' if outcome.kept else ''}files were withheld"
            console.print(
                f"recover failed {run}{detail} ({fate})",
                style="red", markup=False,
            )
        elif outcome.status == "unrecorded":  # the detail holds the record to keep, as JSON
            ok = False
            console.print(
                f"recovered {run}, but not recorded{detail}",
                style="red", markup=False, highlight=False, soft_wrap=True,
            )
        elif outcome.status == "held":
            ok = False
            console.print(
                f"held {run}{detail}", style="yellow", markup=False, soft_wrap=True
            )
        elif outcome.status == "recovered":
            console.print(f"recovered {run}{detail}", style="green", markup=False)
        else:
            console.print(
                f"{outcome.status} {run}{detail}", style="yellow", markup=False
            )
        if outcome.status != "finished":
            call = unfinished_call_text(store / outcome.run_id) or "not known"
            console.print(f"  call: {call}", markup=False, highlight=False, soft_wrap=True)
    return ok


def _print_troubleshooting_pointer(*sections: str) -> None:
    """After a failed check: where the fix is documented, and the offline handoff.

    Every line is static text: no check output, path or value is repeated here,
    so it is safe to paste into a ticket together with the command you ran.
    """
    console.print()
    where = f" ({', '.join(repr(s) for s in sections)})" if sections else ""
    console.print(f"[dim]Troubleshooting:[/dim] {escape(TROUBLESHOOTING_DOC)}{escape(where)}")
    online = troubleshooting_url()
    if online:
        console.print(f"[dim]Online copy:[/dim] {escape(online)}", soft_wrap=True)
    console.print(
        "[dim]Need help from someone else?[/dim] [bold]nova support-bundle[/bold] writes a "
        "redacted diagnostics archive on this computer (nothing is uploaded). "
        "Read its MANIFEST.txt and logs/ before you share it."
    )


#: Uncovered packages named before the list is cut.
_UNCOVERED_SHOWN = 10
#: Control (C0, DEL, C1), format (bidi overrides, zero-width) and line/paragraph separators.
_UNPRINTABLE = frozenset({"Cc", "Cf", "Zl", "Zp"})


def _plain(text: str, limit: int = 200) -> str:
    """Snapshot text made safe to print: no control or bidi characters, no Rich markup."""
    import unicodedata

    text = "".join(c for c in text if unicodedata.category(c) not in _UNPRINTABLE)
    return escape(text if len(text) <= limit else text[: limit - 1] + "…")


def _print_cve_report(snapshot_path: Optional[Path]) -> bool:
    """Print the --check-cves report; True when no installed package has an advisory."""
    import datetime as dt

    from novafabric.export_blob import advisory_snapshot as snapshots

    console.print()
    console.print("[bold]Known advisories (offline snapshot)[/bold]")
    if snapshot_path is None:
        console.print(
            "[red]FAIL[/red] --check-cves needs an advisory snapshot: pass "
            "--advisory-snapshot FILE or set NOVAFABRIC_ADVISORY_SNAPSHOT. "
            "Nothing was checked. The script that writes one, "
            "scripts/build_advisory_snapshot.py, is not in the installed package: run it "
            "from a source checkout on a connected machine. "
            "nova doctor never goes online: nothing is fetched.",
            soft_wrap=True,
        )
        return False
    try:
        snapshot = snapshots.load_snapshot(snapshot_path)
    except snapshots.AdvisorySnapshotError as exc:
        console.print(f"[red]FAIL[/red] {_plain(str(exc), 400)}", soft_wrap=True)
        return False

    report = snapshots.check_installed(snapshot, snapshots.installed_distributions())
    taken = report.snapshot_at.astimezone(dt.UTC)
    elapsed = dt.datetime.now(dt.UTC) - taken
    if elapsed < dt.timedelta(0):
        age = "dated in the future: check this host's clock and the snapshot's origin"
    else:
        age = f"{elapsed.days} day{'s' if elapsed.days != 1 else ''} old"
    console.print(
        f"Snapshot from {_plain(report.source)}, as of {escape(taken.date().isoformat())} "
        f"({escape(age)}). Advisories published after that date are not shown.",
        soft_wrap=True,
    )
    for package in report.affected:
        console.print(f"[red]FAIL[/red] {_plain(package.name)} {_plain(package.version)}")
        for adv in package.advisories:
            fixed = f", fixed in {_plain(', '.join(adv.fixed_in))}" if adv.fixed_in else ""
            summary = f": {_plain(adv.summary)}" if adv.summary else ""
            console.print(
                f"     {_plain(adv.id)} ({_plain(adv.severity)}){fixed}{summary}", soft_wrap=True
            )
    if report.uncovered:
        names = []
        for item in report.uncovered[:_UNCOVERED_SHOWN]:
            also = (
                f" (snapshot has {_plain(', '.join(item.snapshot_versions))})"
                if item.snapshot_versions
                else ""
            )
            names.append(f"{_plain(item.name)} {_plain(item.version)}{also}")
        more = len(report.uncovered) - _UNCOVERED_SHOWN
        tail = f", and {more} more" if more > 0 else ""
        count = len(report.uncovered)
        console.print(
            f"[yellow]WARN[/yellow] {escape(count)} installed "
            f"package{'s are' if count != 1 else ' is'} "
            f"not covered by the snapshot, so not checked: "
            f"{escape('; '.join(names))}{escape(tail)}",
            soft_wrap=True,
        )
    if report.affected:
        count = len(report.affected)
        console.print(
            f"{escape(count)} installed package{'s have' if count != 1 else ' has'} advisories "
            f"in the snapshot; {escape(report.clean)} covered package"
            f"{'s have' if report.clean != 1 else ' has'} none.",
            soft_wrap=True,
        )
        return False
    if report.clean == 0:
        console.print(
            "[red]FAIL[/red] The snapshot covers none of the packages installed here, so "
            "nothing was checked. Build it from the pins this environment was installed from.",
            soft_wrap=True,
        )
        return False
    console.print(
        f"[green]PASS[/green] No advisory in the snapshot affects the {escape(report.clean)} "
        f"covered "
        f"package{'s' if report.clean != 1 else ''} installed here.",
        soft_wrap=True,
    )
    return True


_STATUS_STYLE = {
    "PASS": "[green]PASS[/green]",
    "FAIL": "[red]FAIL[/red]",
    "WARN": "[yellow]WARN[/yellow]",
    "SKIP": "[dim]SKIP[/dim]",
}


def _print_server_preflight(config_path: Optional[Path]) -> bool:
    """Print the --check-server report; True when no check FAILed."""
    from novafabric.cli._server_preflight import run_server_preflight

    results = run_server_preflight(config_path)

    console.print()
    console.print("[bold]Server deployment preflight[/bold] [dim](read-only)[/dim]")
    table = Table.grid(padding=(0, 2))
    table.add_column(no_wrap=True)
    table.add_column(style="cyan", no_wrap=True)
    table.add_column()
    for result in results:
        detail = escape(result.detail)
        if result.fix:
            detail += f"\n[dim]fix:[/dim] {escape(result.fix)}"
        table.add_row(_STATUS_STYLE[result.status], result.name, detail)
    console.print(table)

    counts = dict.fromkeys(_STATUS_STYLE, 0)
    for result in results:
        counts[result.status] += 1
    console.print()
    console.print(
        f"  {counts['PASS']} pass, {counts['WARN']} warn, "
        f"{counts['FAIL']} fail, {counts['SKIP']} skip"
    )
    return counts["FAIL"] == 0


def _print_storage_report(info: StorageInfo) -> None:
    console.print()
    console.print("[bold]Storage backend[/bold]")

    summary = Table.grid(padding=(0, 2))
    summary.add_column(style="dim")
    summary.add_column()

    summary.add_row("Backend", f"[cyan]{info.backend}[/cyan]")

    if info.db_path:
        summary.add_row("DB path", escape(info.db_path))

    if info.db_exists is False:
        # Read-only check: say what first use would do instead of doing it.
        summary.add_row(
            "Status",
            "[yellow]does not exist[/yellow] — would be created on first use "
            "[dim](this check creates nothing)[/dim]",
        )
        console.print(summary)
        return

    if info.schema_version is not None:
        summary.add_row("Schema version", str(info.schema_version))
    elif info.backend == "sqlite":
        summary.add_row("Schema version", "[dim]not initialised[/dim]")

    if info.migration_pending is True:
        # ADR-0211 D5: name the registry track explicitly — a bare
        # `nova db upgrade` migrates the MetadataStore tier, not this DB.
        upgrade = nova_command(
            "nova db upgrade", options=[("--track", "registry"), ("--backend", info.backend)]
        )
        summary.add_row(
            "Migrations",
            f"[yellow]pending[/yellow] — run [bold]{escape(upgrade)}[/bold]",
        )
    elif info.migration_pending is False:
        summary.add_row("Migrations", "[green]up to date[/green]")
    else:
        summary.add_row("Migrations", "[dim]not checked[/dim]")

    console.print(summary)

    if info.row_counts:
        console.print()
        console.print("[bold]Row counts[/bold]")
        tbl = Table(show_header=True, header_style="bold")
        tbl.add_column("Table")
        tbl.add_column("Rows", justify="right")
        for table, count in sorted(info.row_counts.items()):
            tbl.add_row(escape(table), str(count))  # names as the database has them
        console.print(tbl)
    elif info.db_path:
        console.print()
        console.print("[dim]No tables found — database may not be initialised.[/dim]")


def _print_scheduler_report(diagnosis: SchedulerEnvDiagnosis) -> None:
    console.print()
    console.print("[bold]Scheduler / env-var contract[/bold]")

    summary = Table.grid(padding=(0, 2))
    summary.add_column(style="dim")
    summary.add_column()

    summary.add_row(
        "Scheduler detected",
        diagnosis.scheduler_detected or "[dim]none[/dim]",
    )
    summary.add_row(
        "NOVAFABRIC_* contract vars",
        "[green]present[/green]" if diagnosis.contract_vars_present else "[yellow]absent[/yellow]",
    )
    if diagnosis.slurm_export_env is not None:
        summary.add_row("SLURM_EXPORT_ENV", escape(diagnosis.slurm_export_env))

    console.print(summary)

    if diagnosis.ok:
        console.print()
        console.print("[green]OK[/green] — no scheduler/env-var contract mismatch detected.")
        return

    console.print()
    console.print("[red]Mismatch detected[/red]")
    for issue in diagnosis.issues:
        console.print(f"  - {escape(issue)}")
    if diagnosis.remediation:
        console.print()
        console.print("[bold]Remediation[/bold]")
        for hint in diagnosis.remediation:
            console.print(f"  - {escape(hint)}")

    console.print()


def _print_extras_report() -> None:
    """Report each optional extra as complete or incomplete, and how to fix it.

    Diagnostic only — it never changes the exit code. A missing extra is a
    deliberate choice for most installs (there are 32 of them, and nobody wants all
    of them), so treating absence as failure would make `nova doctor` red for
    almost everyone.
    """
    extras = declared_extras()

    console.print()
    console.print("[bold]Optional extras[/bold]")

    if not extras:
        console.print(
            "  [yellow]No extras declared in the installed metadata.[/yellow] This is "
            "expected when running from a source checkout rather than an installed "
            "distribution."
        )
        return

    table = Table.grid(padding=(0, 2))
    table.add_column(width=2)
    table.add_column(style="cyan", no_wrap=True)
    table.add_column()

    incomplete: list[str] = []
    for extra in extras:
        # `all` just re-exports the others; reporting it doubles every line.
        if extra == "all":
            continue
        required = extra_requirements(extra)
        if not required:
            continue
        missing = missing_requirements(extra)
        if missing:
            incomplete.append(extra)
            table.add_row("[red]✗[/red]", extra, f"[dim]missing:[/dim] {', '.join(missing)}")
        else:
            table.add_row("[green]✓[/green]", extra, f"[dim]{', '.join(required)}[/dim]")

    console.print(table)
    console.print()

    if not incomplete:
        console.print("  [green]All declared extras are fully installed.[/green]")
        return

    console.print(
        f"  {len(incomplete)} of {escape(len(extras) - 1)} extras incomplete. Features that "
        f"depend on them will fail at import."
    )
    console.print("  Install one with:")
    for extra in incomplete[:3]:
        console.print(f"    {escape(install_command(extra))}")
    if len(incomplete) > 3:
        console.print(f"    [dim]… and {escape(len(incomplete) - 3)} more listed above[/dim]")
    console.print("  [dim]Developing on the repo? `uv sync --all-extras` installs every one.[/dim]")
    console.print(f"  [dim]See 'Missing optional extras' in {escape(TROUBLESHOOTING_DOC)}.[/dim]")


def _legacy_token_count() -> tuple[int | None, str]:
    """Count cleartext serve-token records, as ``(count, "")``.

    Returns ``(None, reason)`` when the store, or a line of it, cannot be read, which
    is not the same as zero records. Never raises: a diagnostic must not break the command.
    """
    try:
        from novafabric.serve.token_store import legacy_plaintext_count, unreadable_lines

        damaged = unreadable_lines()  # raises for a store that load() takes for absent
        count = legacy_plaintext_count()
        if damaged:
            return None, (
                f"{len(damaged)} damaged record(s) (first at line {damaged[0]}), each of which "
                f"may hold a secret in cleartext; {count} other record(s) do"
            )
        return count, ""
    except Exception as exc:  # noqa: BLE001 — a diagnostic must not break the command
        return None, str(exc) or type(exc).__name__


def _print_other_state_root_report() -> None:
    """Name seal bundles that are only in an older state location.

    The seal commands, the server and the dashboard write ``seal_data_dir()`` and still
    read the older places. This lists the capsules with a bundle not yet copied and names
    the command that copies it. It reads no bundle and moves nothing. Prints nothing when
    there is no older location or nothing is left there.
    """
    current = seal_data_dir()
    for other in seal_fallback_data_dirs(current):
        capsules = uncopied_capsules(current, other)
        if not capsules:
            continue
        console.print()
        console.print("[bold]Seal bundles[/bold]")
        console.print(
            f"{len(capsules)} capsule(s) have a seal bundle only in another state location, "
            f"{other}; it is read from there, and new bundles are written to {current}.",
            markup=False,
            soft_wrap=True,
        )
        for capsule in capsules[:20]:
            console.print(f"  {capsule}", markup=False)
        if len(capsules) > 20:
            console.print(f"  ... and {len(capsules) - 20} more", markup=False)
        console.print("To see what would be copied (nothing is written without --apply):")
        console.print("  nova seal migrate-bundles", markup=False)


def _print_knowledge_graph_report() -> None:
    """Say that a server worker crashed closing the graph store; else print nothing."""
    from novafabric.cli._troubleshoot import State, check_knowledge_graph

    finding = check_knowledge_graph()
    if finding.state is not State.UNKNOWN:
        return
    console.print()
    console.print("[bold]Knowledge graph[/bold]")
    for line in (finding.known, f"next: {finding.next_step}"):
        console.print(line, markup=False, highlight=False, soft_wrap=True)


def _print_legacy_token_report(*, explicit: bool) -> int | None:
    """Report serve tokens whose secret is still stored in the clear (ADR-0252).

    ADR-0252 stopped writing the secret itself; it could not rewrite records
    already on disk. Without this report an operator has no way to learn that
    those records are still there, which would leave the migration half-done and
    silent — the token store would be *newly* correct and *historically* leaky
    with nothing saying so.
    """
    count, reason = _legacy_token_count()
    if count is None:
        console.print()
        console.print("[bold]Serve tokens[/bold]")
        console.print(f"cannot read token store: {reason}", markup=False, soft_wrap=True)
        return None
    if count == 0:
        if explicit:
            console.print()
            console.print("[bold]Serve tokens[/bold]")
            console.print("[green]OK[/green] — no token secret is stored in cleartext.")
        return count
    console.print()
    console.print("[bold]Serve tokens[/bold]")
    console.print(
        f"[red]{escape(count)} token record(s) still store the secret in cleartext[/red] "
        "(pre-ADR-0252 records; newly issued tokens store only a fingerprint)."
    )
    console.print()
    console.print("[bold]Remediation[/bold]")
    console.print("  - revoke each affected token and issue a replacement")
    console.print(
        "  - the running dashboard exposes them: GET /api/admin/tokens, "
        "DELETE /api/admin/tokens/{fingerprint}"
    )
    return count
