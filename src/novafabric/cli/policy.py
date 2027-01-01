from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.table import Table

from novafabric.cli._markup import safe as escape
from novafabric.cli._output import emit_json
from novafabric.cli._path_arg import (
    policy_db_to_read,
    policy_db_to_write,
    require_directory,
    require_local_path,
)
from novafabric.policy._opa_engine import _get_bundle_default

console = Console(emoji=False)
err_console = Console(emoji=False, stderr=True)


def _resolve_policy_db(db: Optional[Path]) -> Path:
    """An explicit ``--db``, else the resolved NovaSeal log (exit 2 if unusable)."""
    if db is not None:
        return db
    from novafabric.promote.policy_location import (  # noqa: PLC0415
        PolicyDbLocationError,
        default_policy_db,
    )

    try:
        return default_policy_db()
    except PolicyDbLocationError as exc:
        err_console.print(f"[red]Error:[/red] {escape(str(exc))}")
        raise typer.Exit(code=2) from None
app = typer.Typer(
    help="Manage and test OPA Rego promotion policies.",
    no_args_is_help=True,
)


@app.command("test")
def policy_test(
    bundle: str = typer.Option(
        None,
        "--bundle",
        help="Rego bundle directory (default: built-in bundle)",
    ),
) -> None:
    """Run the OPA Rego test suite against the policy bundle.

    Requires `opa` on PATH. Install from https://www.openpolicyagent.org/

    Scope: policy bundle directory.

    \b
    Examples:
      # Test with the built-in bundle
      nova policy test

      # Test with a custom bundle
      nova policy test --bundle path/to/my-bundle/
    """
    from novafabric.policy._bundle_tests import nothing_to_test  # noqa: PLC0415
    from novafabric.policy._opa_sandbox import (  # noqa: PLC0415
        OpaNotFoundError,
        OpaSandboxError,
        prepare,
        run_opa,
    )

    # An unset variable gives "", which ran the built-in tests and passed.
    if bundle is not None and not bundle.strip():
        err_console.print("[red]Error:[/red] --bundle must not be empty")
        raise typer.Exit(code=2)
    bundle_path = bundle or str(_get_bundle_default())
    # opa exits 0 when it finds nothing to test.
    if why := nothing_to_test(bundle_path):
        err_console.print(
            f"[red]Error:[/red] nothing was tested: {escape(why)} in {escape(bundle_path)}",
            soft_wrap=True,
        )
        raise typer.Exit(code=2)
    # Same sandbox as every other opa NovaFabric starts: no inherited
    # environment, no opa.runtime/http.send/net.lookup_ip_addr, no network.
    try:
        result = run_opa(
            prepare(), "test", [bundle_path, "--verbose"], timeout=None, capture=False
        )
    except OpaNotFoundError:
        console.print(
            "[red]opa binary not found on PATH. "
            "Install OPA: https://www.openpolicyagent.org/docs/latest/#running-opa[/red]"
        )
        raise typer.Exit(code=1)
    except OpaSandboxError as exc:
        console.print(f"[red]opa sandbox unavailable, refusing to run: {escape(str(exc))}[/red]")
        raise typer.Exit(code=1)
    raise typer.Exit(code=result.returncode)


@app.command("explain")
def policy_explain(
    decision_id: str = typer.Argument(
        ..., help="Decision ID of the policy evaluation, as recorded in the audit log."
    ),
    audit_log_path: Optional[str] = typer.Option(
        None,
        "--audit-log",
        help=(
            "Path to the audit log JSONL file (default: $NOVAFABRIC_AUDIT_LOG_PATH, "
            "else $XDG_DATA_HOME/novafabric/audit.jsonl, else "
            "~/.local/share/novafabric/audit.jsonl)"
        ),
    ),
) -> None:
    """Show the full decision record for a past policy evaluation.

    Exits 1 when the decision id is not in the log, and also when the audit
    log is missing, is not a file, or holds a line that is not an audit entry:
    a log that cannot be read is never reported as "not found".

    Scope: audit log (read-only).

    \b
    Examples:
      nova policy explain <decision-id>
      nova policy explain <decision-id> --audit-log /custom/audit.jsonl
    """
    from novafabric.audit import AuditLog, resolve_audit_log_path

    path = (
        Path(audit_log_path).expanduser() if audit_log_path else resolve_audit_log_path()
    )
    # Checked before AuditLog(), whose constructor creates the parent directory:
    # a read-only lookup must not create directories at a mistyped --audit-log.
    if not path.is_file():
        state = "is not a file" if path.exists() else "not found"
        err_console.print(
            f"[red]Audit log {escape(state)}:[/red] {escape(str(path))}", soft_wrap=True
        )
        raise typer.Exit(code=1)
    bad_lines: list[int] = []
    try:
        entries = AuditLog(path).query(bad_lines=bad_lines)
    except OSError as exc:
        err_console.print(
            f"[red]Cannot read audit log {escape(str(path))}:[/red] "
            f"{escape(exc.strerror or type(exc).__name__)}",
            soft_wrap=True,
        )
        raise typer.Exit(code=1) from None
    if bad_lines:
        # Line numbers only: the text is private. The entry asked for may be one of them.
        err_console.print(
            f"[yellow]Audit log {escape(str(path))} is damaged:[/yellow] "
            f"{len(bad_lines)} line(s) are not a valid audit entry "
            f"(first: line {escape(bad_lines[0])})",
            soft_wrap=True,
        )
    match = [
        e
        for e in entries
        if e.entry_id == decision_id or e.details.get("decision_id") == decision_id
    ]
    if not match:
        # decision_id is whatever the caller typed: escape it, or an id such as
        # "abc[/x]" ends in a MarkupError traceback instead of this message.
        console.print(f"[red]Decision ID not found: {escape(decision_id)}[/red]")
        raise typer.Exit(code=1)
    for e in match:
        emit_json(e.model_dump_json(indent=2))


@app.command("sign")
def policy_sign(
    key: Path = typer.Option(..., "--key", help="Path to ECDSA P-256 private key PEM"),
    cert: Path = typer.Option(..., "--cert", help="Path to X.509 certificate PEM"),
    proposer_subjects: str = typer.Option(
        ..., "--proposer-subjects", help="Comma-separated list of proposer subject CNs"
    ),
    approver_subjects: str = typer.Option(
        ..., "--approver-subjects", help="Comma-separated list of approver subject CNs"
    ),
    bypass_valid_hours: int = typer.Option(
        24, "--bypass-valid-hours", help="Bypass validity window in hours (1-168)"
    ),
    db_path: Optional[Path] = typer.Option(
        None,
        "--db",
        parser=policy_db_to_write,
        metavar="PATH",
        help=(
            "Promotion-policy SQLite DB. Default: the NovaSeal Merkle log — "
            "NOVAFABRIC_SEAL_DB_PATH, then merkle_db in novaseal.yaml, then "
            "$NOVAFABRIC_HOME/novaseal-merkle.db (the store the dashboard reads)."
        ),
    ),
) -> None:
    """Sign and store a new promotion policy.

    Creates a versioned ECDSA-signed policy predicate controlling who can
    propose and who can approve promotions in the maker-checker workflow.
    The bypass validity window limits how long an emergency bypass is valid.
    Nothing is stored (exit 1) when the key does not match the certificate, or
    the certificate is expired or not yet valid.

    Scope: policy store.

    \b
    Examples:
      nova policy sign \\
        --key ~/.novafabric/keys/policy.key \\
        --cert ~/.novafabric/keys/policy.crt \\
        --proposer-subjects "alice" \\
        --approver-subjects "bob,carol"
    """
    require_local_path(db_path, "--db")
    if not (1 <= bypass_valid_hours <= 168):
        err_console.print(
            f"[red]Error:[/red] --bypass-valid-hours must be between 1 and 168 "
            f"(got {escape(bypass_valid_hours)})"
        )
        raise typer.Exit(code=1)

    from novafabric.promote.exceptions import PredicateValidationError
    from novafabric.promote.policy_store import PolicyStore
    from novafabric.promote.predicates import (
        POLICY_PAYLOAD_TYPE,
        build_policy_predicate,
        sign_promote_envelope,
        validate_predicate,
    )

    proposers = [s.strip() for s in proposer_subjects.split(",") if s.strip()]
    approvers = [s.strip() for s in approver_subjects.split(",") if s.strip()]

    if not proposers:
        err_console.print("[red]Error:[/red] --proposer-subjects must not be empty")
        raise typer.Exit(code=1)
    if not approvers:
        err_console.print("[red]Error:[/red] --approver-subjects must not be empty")
        raise typer.Exit(code=1)

    predicate = build_policy_predicate(proposers, approvers, bypass_valid_hours)

    try:
        validate_predicate("promote_policy_v1.json", predicate)
    except PredicateValidationError as exc:  # pragma: no cover
        err_console.print(f"[red]Schema validation error:[/red] {escape(str(exc))}")
        raise typer.Exit(code=1)

    payload = json.dumps(predicate).encode()
    try:
        envelope = sign_promote_envelope(payload, POLICY_PAYLOAD_TYPE, key, cert)
    except Exception as exc:
        err_console.print(f"[red]Signing error:[/red] {escape(str(exc))}")
        raise typer.Exit(code=1)

    store_path = _resolve_policy_db(db_path)
    policy_store = PolicyStore(store_path)
    version = policy_store.put(envelope.decode("utf-8"))

    console.print(f"[green]Policy signed and stored:[/green] version {escape(version)}")
    console.print(f"  store: {escape(str(store_path))}", soft_wrap=True)
    console.print(f"  proposers: {escape(str(proposers))}")
    console.print(f"  approvers: {escape(str(approvers))}")
    console.print(f"  bypass_valid_hours: {escape(bypass_valid_hours)}")


@app.command("list")
def policy_list(
    db: Optional[Path] = typer.Option(
        None,
        "--db",
        parser=policy_db_to_read,
        metavar="PATH",
        help=(
            "Promotion-policy SQLite DB. Default: the NovaSeal Merkle log — "
            "NOVAFABRIC_SEAL_DB_PATH, then merkle_db in novaseal.yaml, then "
            "$NOVAFABRIC_HOME/novaseal-merkle.db (the store the dashboard reads)."
        ),
    ),
    namespace: Optional[str] = typer.Option(
        None,
        "--namespace",
        "-n",
        help="Filter signed policies to this namespace (default: all)",
    ),
    bundle: Optional[str] = typer.Option(
        None,
        "--bundle",
        help="Rego bundle directory (default: built-in bundle)",
    ),
) -> None:
    """List Rego policy files and signed promotion policies.

    Scope: policy bundle + policy store.

    \b
    Examples:
      nova policy list
      nova policy list --namespace production
    """
    require_local_path(db, "--db")
    from novafabric.promote.policy_location import legacy_policy_db
    from novafabric.promote.policy_store import PolicyStore

    # ── Section 1: Rego bundle files ─────────────────────────────────────────
    if bundle is not None:
        # An empty value is "." to Path, which would list the working directory.
        if not bundle.strip():
            err_console.print("[red]Error:[/red] --bundle must not be empty")
            raise typer.Exit(code=2)
        require_directory(Path(bundle), "--bundle", must_exist=True)
    bundle_path = Path(bundle) if bundle is not None else _get_bundle_default()
    rego_files = sorted(bundle_path.rglob("*.rego")) if bundle_path.exists() else []

    if rego_files:
        tbl = Table(
            title=f"Rego Bundle  ({escape(str(bundle_path))})",
            show_header=True,
            header_style="bold cyan",
        )
        tbl.add_column("File", style="cyan")
        tbl.add_column("Size", justify="right")
        for f in rego_files:
            size = f.stat().st_size
            size_str = f"{size / 1024:.1f} KB" if size >= 1024 else f"{size} B"
            tbl.add_row(escape(str(f.relative_to(bundle_path))), size_str)
        console.print(tbl)
    else:
        console.print(
            f"[yellow]No Rego files found in bundle:[/yellow] {escape(str(bundle_path))}",
            soft_wrap=True,
        )

    # ── Section 2: signed promotion policies ─────────────────────────────────
    # Resolve DB path: explicit flag, else the resolved NovaSeal log — the
    # store `nova policy sign` writes and the dashboard reads.
    db_path = _resolve_policy_db(db)

    if not db_path.exists():
        console.print(
            f"\n[dim]No signed promotion policies found "
            f"(DB not yet created: {escape(str(db_path))})[/dim]",
            soft_wrap=True,
        )
        legacy = legacy_policy_db() if db is None else None
        if legacy is not None:
            legacy_text = escape(str(legacy))
            console.print(
                f"[yellow]Note:[/yellow] a policy store exists at the old default "
                f"{legacy_text}; list it with [bold]--db {legacy_text}[/bold]."
            )
        return

    try:
        store = PolicyStore(db_path)
        rows = store.list_all(namespace=namespace)
        store.close()
    except Exception as exc:  # noqa: BLE001
        err_console.print(
            f"[red]Error reading PolicyStore ({escape(str(db_path))}):[/red] {escape(str(exc))}",
            soft_wrap=True,
        )
        raise typer.Exit(code=1)

    if not rows:
        ns_hint = f" (namespace={namespace!r})" if namespace else ""
        console.print(
            f"\n[yellow]No signed promotion policies found{escape(ns_hint)}.[/yellow]"
        )
        return

    ptbl = Table(
        title=f"Signed Promotion Policies  ({escape(str(db_path))})",
        show_header=True,
        header_style="bold magenta",
    )
    ptbl.add_column("Version", justify="right")
    ptbl.add_column("Namespace")
    ptbl.add_column("Created At")
    for row in rows:
        ptbl.add_row(
            str(row["version"]),
            escape(str(row["namespace"])),
            escape(str(row["created_at"])),
        )
    console.print(ptbl)
