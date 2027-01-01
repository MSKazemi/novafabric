"""nova audit-log — SIEM egress for local audit logs (ADR-0191, experimental).

``nova audit-log export`` one-shot-exports the hash-chained audit log
(``--source audit``) or the dashboard mutation log (``--source dashboard``)
over a time window, in ``jsonl`` (native), ``ocsf`` or ``cef`` format, to
stdout or a file. Every line passes the deny-by-default redaction pipeline;
the first line is a manifest recording the redaction-ruleset versions (a
JSON line for the JSON formats, a CEF event for ``cef``, so that stream
stays pure CEF). Transport is the site shipper's job — there is no network
sender here.

Namespace note (ADR-0191 D1): ``nova audit`` is the compliance
control-mapping engine; the security-log surface deliberately lives under
the separate ``nova audit-log`` group.

Exit codes: 0 = exported OK; 2 = bad parameters; 3 = chain verification
failed (the export is still written — tamper evidence must be
distinguishable, not suppressed), or ``export`` found no audit log although
this host's records show that one was written (as ``nova seal log verify``
exits 3 for a log that is not there).
"""

from __future__ import annotations

import base64
import json
import os
import sys
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Optional

import typer
from rich.console import Console

from novafabric.cli._markup import safe as escape
from novafabric.cli._path_arg import require_writable_file

app = typer.Typer(
    name="audit-log",
    help=(
        "Export local audit logs for SIEM ingestion: OCSF or native JSONL "
        "(experimental, ADR-0191). The site's shipper does transport."
    ),
    no_args_is_help=True,
)

err_console = Console(emoji=False, stderr=True)


def _say_unreadable(count: int, first: list[int], left_out_of: str) -> None:
    """Say how many lines were left out, and which; the dashboard log has no chain to break."""
    if not count:
        return
    lines = ", ".join(map(str, first))
    more = ", …" if count > len(first) else ""
    err_console.print(
        f"[yellow]![/yellow] {escape(count)} line(s) could not be read and "
        f"are not in the {escape(left_out_of)}: line(s) {escape(lines)}{escape(more)}",
        highlight=False,
        soft_wrap=True,
    )


def _say_unreadable_now(lineno: int) -> None:
    err_console.print(
        f"[yellow]![/yellow] line {escape(lineno)} could not be read and is not in the stream",
        highlight=False,
        soft_wrap=True,
    )


def _record_that_needed_the_audit_log() -> str | None:
    """A record on this host that is written only after an audit entry, or None.

    Nothing records that an audit log was ever written, so a deleted log and one that
    never existed look the same. A seal bypass and a legal hold are both refused when
    the log cannot take their entry, so either one shows that there was a log. Releases
    before v0.107.0 did not audit a bypass, so only a bundle that signed ``issued_at``
    (v0.111.0 and later) counts.
    """
    from novafabric._paths import seal_data_dir, seal_fallback_data_dirs
    from novafabric.retention.holds import HOLDS_FILENAME, hold_roots

    data_dir = seal_data_dir()
    for base in (data_dir, *seal_fallback_data_dirs(data_dir)):
        if any(map(_bypass_signed_when, (base / "promote").glob("*/bypass/*.json"))):
            return "a stored seal bypass"
    for root in hold_roots():
        if any(ledger.is_file() and ledger.stat().st_size for ledger in
               root.glob(f"*/{HOLDS_FILENAME}")):
            return "a legal hold"
    return None


def _bypass_signed_when(bundle: Path) -> bool:
    """Whether the bypass envelope in *bundle* signed ``issued_at``; no signature check."""
    try:
        if not bundle.is_file() or bundle.stat().st_size > 1024 * 1024:
            return False
        payload = json.loads(base64.b64decode(json.loads(bundle.read_bytes())["payload"]))
        return "issued_at" in payload
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return False


def _say_missing_log(source: str, path: Path) -> None:
    """Say that no log is there; exit 3 when the audit log must have existed."""
    record = _record_that_needed_the_audit_log() if source == "audit" else None
    where = str(path)
    if record is not None:
        err_console.print(
            f"[red]✗[/red] no audit log at {escape(where)}, but this host holds {escape(record)}, "
            "which was written only after an entry in one: the log was moved or deleted, "
            "or is named differently here (NOVAFABRIC_AUDIT_LOG_PATH, XDG_DATA_HOME). "
            "No entry was exported.",
            highlight=False,
            soft_wrap=True,
        )
        raise typer.Exit(code=3)
    name = "audit" if source == "audit" else "dashboard audit"
    hint = (
        " No seal bypass or legal hold here shows that one was written; without such a "
        "record a deleted log cannot be told from one that never existed."
        if source == "audit"
        else ""
    )
    err_console.print(
        f"[yellow]![/yellow] no {escape(name)} log at {escape(where)}: "
        f"there was nothing to export.{escape(hint)}",
        highlight=False,
        soft_wrap=True,
    )


def _parse_cli_ts(value: str, flag: str) -> datetime:
    try:
        ts = datetime.fromisoformat(value)
    except ValueError as exc:
        raise typer.BadParameter(
            f"{flag} must be an ISO-8601 timestamp (got {value!r})"
        ) from exc
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return ts


def _refuse_an_audit_log(out: Path) -> None:
    """Exit 2 when ``--out`` is one of the audit logs.

    Opening it for the output would empty the log, or append the export to it.
    Both logs are refused: an export of one must not overwrite the other.
    """
    from novafabric.audit.siem_export import KNOWN_SOURCES, default_source_path

    for name in sorted(KNOWN_SOURCES):
        log = default_source_path(name)
        try:
            same = os.path.realpath(out) == os.path.realpath(log) or (
                out.exists() and log.exists() and out.samefile(log)
            )
        except OSError:
            same = False  # a path that cannot be searched: opening --out reports it
        if same:
            err_console.print(
                f"[red]✗[/red] --out is the {escape(name)} log ({escape(str(log))}); "
                "name another file."
            )
            raise typer.Exit(code=2)


@app.command("export")
def export_cmd(
    source: Annotated[
        str,
        typer.Option(
            "--source",
            help="Audit source: 'audit' (hash-chained log) or 'dashboard' "
            "(nova serve mutation log).",
        ),
    ] = "audit",
    fmt: Annotated[
        str,
        typer.Option(
            "--format",
            help="Output format: 'jsonl' (native, zero-mapping-loss), "
            "'ocsf' (OCSF classes; unmapped fields preserved verbatim) or "
            "'cef' (ArcSight CEF:0 for legacy collectors).",
        ),
    ] = "jsonl",
    since: Annotated[
        Optional[str],
        typer.Option(
            "--since",
            help="Inclusive ISO-8601 lower bound (naive = UTC).",
            show_default=False,
        ),
    ] = None,
    until: Annotated[
        Optional[str],
        typer.Option(
            "--until",
            help="Exclusive ISO-8601 upper bound (naive = UTC).",
            show_default=False,
        ),
    ] = None,
    out: Annotated[
        Optional[Path],
        typer.Option(
            "--out",
            help="Output file (default: stdout); not an audit log.",
            show_default=False,
        ),
    ] = None,
) -> None:
    """Export an audit source over a time window, redacted, one entry per line.

    For the chained source the whole chain is verified during the walk;
    verification failure exits 3 but the export is still written, so
    pipelines can alert on the tamper evidence itself. A line that cannot be
    read is left out, and stderr gives the count and the line numbers.

    When there is no log file, stderr says so. The exit code is 3 if this host
    holds a seal bypass or a legal hold, which is written only after an audit
    entry, and 0 otherwise, as on a new installation.

    \b
    Examples:
      nova audit-log export --source audit --format ocsf --out audit.ocsf.jsonl
      nova audit-log export --source audit --format cef --out audit.cef
      nova audit-log export --source dashboard --since 2026-07-01T00:00:00Z
    """
    from novafabric.audit.siem_export import (
        KNOWN_SOURCES,
        SiemExportError,
        export_entries,
    )

    if source not in KNOWN_SOURCES:
        supported = " or ".join(f"'{s}'" for s in sorted(KNOWN_SOURCES))
        raise typer.BadParameter(
            f"--source must be {supported}. Server route events are written "
            "to the dashboard log, so 'dashboard' already covers them; there "
            "is no separate 'server' source (OQ-038, resolved)."
        )
    if fmt not in ("jsonl", "ocsf", "cef"):
        raise typer.BadParameter("--format must be 'jsonl', 'ocsf' or 'cef'")

    since_ts = _parse_cli_ts(since, "--since") if since else None
    until_ts = _parse_cli_ts(until, "--until") if until else None

    if out is not None:
        _refuse_an_audit_log(out)
        require_writable_file(out, "--out")

    try:
        if out is not None:
            with out.open("w", encoding="utf-8") as fh:
                result = export_entries(
                    source=source, fmt=fmt, out=fh, since=since_ts, until=until_ts
                )
        else:
            result = export_entries(
                source=source, fmt=fmt, out=sys.stdout, since=since_ts, until=until_ts
            )
    except SiemExportError as exc:
        err_console.print(f"[red]✗[/red] {escape(exc)}")
        raise typer.Exit(code=2) from exc

    err_console.print(
        f"[dim]exported {escape(result.entries_exported)} entr"
        f"{'y' if result.entries_exported == 1 else 'ies'} "
        f"(source={escape(source)}, format={escape(fmt)})[/dim]"
    )
    if result.missing_source is not None:
        _say_missing_log(source, result.missing_source)
    _say_unreadable(result.unreadable_count, result.unreadable_lines, "export")

    if result.chain_errors:
        for error in result.chain_errors:
            err_console.print(f"[red]✗ chain[/red] {escape(error)}")
        err_console.print(
            "[red]✗ Chain verification FAILED — the export above is "
            "tamper-evidence, treat it accordingly[/red]"
        )
        raise typer.Exit(code=3)


@app.command("tail")
def tail_cmd(
    source: Annotated[
        str,
        typer.Option(
            "--source",
            help="Audit source: 'audit' (hash-chained log) or 'dashboard' "
            "(nova serve mutation log).",
        ),
    ] = "audit",
    fmt: Annotated[
        str,
        typer.Option(
            "--format",
            help="Output format: 'jsonl' (native, zero-mapping-loss), "
            "'ocsf' (OCSF classes; unmapped fields preserved verbatim) or "
            "'cef' (ArcSight CEF:0 for legacy collectors).",
        ),
    ] = "jsonl",
    follow: Annotated[
        bool,
        typer.Option(
            "--follow/--no-follow",
            "-f",
            help="Keep running and render new entries as they are written.",
        ),
    ] = False,
    from_start: Annotated[
        bool,
        typer.Option(
            "--from-start",
            help="Replay the existing log first, then follow (default: start "
            "at the end, like tail).",
        ),
    ] = False,
    poll_interval: Annotated[
        float,
        typer.Option(
            "--poll-interval",
            max=86_400,
            help="Seconds to wait between polls when the log is idle.",
        ),
    ] = 1.0,
    out: Annotated[
        Optional[Path],
        typer.Option(
            "--out",
            help="Write to a size-bounded rotating file instead of stdout, "
            "for a file shipper to pick up; not an audit log.",
            show_default=False,
        ),
    ] = None,
    max_bytes: Annotated[
        int,
        typer.Option(
            "--max-bytes",
            help="Rotate --out at this size.",
        ),
    ] = 10 * 1024 * 1024,
    backup_count: Annotated[
        int,
        typer.Option(
            "--backup-count",
            help="Rotated generations to keep (0 = truncate, keep none).",
        ),
    ] = 5,
    syslog: Annotated[
        Optional[str],
        typer.Option(
            "--syslog",
            help="Send RFC 5424 messages to a LOCAL syslog endpoint: a unix "
            "socket path (/dev/log) or a loopback host:port. No default.",
            show_default=False,
        ),
    ] = None,
    syslog_transport: Annotated[
        str,
        typer.Option(
            "--syslog-transport",
            help="Transport for --syslog: 'auto' (unix for a path, else udp), "
            "'unix', 'udp', or 'tcp'.",
        ),
    ] = "auto",
) -> None:
    """Stream audit entries to stdout as they are written (experimental).

    A foreground process you run — a systemd unit or sidecar — not a
    NovaFabric-managed daemon. There is no network sink and no default
    endpoint: pipe stdout into your own shipper.

    Starting at the end of the log, the chain check anchors on the last entry
    already there, so the first new entry is verified against it.

    Rotation and in-place truncation of the log are detected and followed.
    Continuity *across* a rotation cannot be verified (the predecessor's
    hash is gone with the old file), so a restart is reported rather than
    passed off as an unbroken chain.

    A line that cannot be read is left out, and stderr gives the count and the
    line numbers; with --follow it also names each one when it is met.

    \b
    Examples:
      nova audit-log tail --follow | your-shipper
      nova audit-log tail --follow --format cef --source dashboard
      nova audit-log tail --from-start --format ocsf
    """
    from novafabric.audit.siem_export import (
        KNOWN_SOURCES,
        SiemExportError,
        follow_entries,
    )
    from novafabric.audit.sinks import RotatingFileSink, SinkError, SyslogSink

    if source not in KNOWN_SOURCES:
        supported = " or ".join(f"'{s}'" for s in sorted(KNOWN_SOURCES))
        raise typer.BadParameter(f"--source must be {supported}")
    if fmt not in ("jsonl", "ocsf", "cef"):
        raise typer.BadParameter("--format must be 'jsonl', 'ocsf' or 'cef'")
    if out is not None and syslog is not None:
        raise typer.BadParameter(
            "--out and --syslog are alternative sinks; pass at most one"
        )

    # Without --follow this is a bounded single pass, so the loop must end
    # after one drain rather than block forever on an idle log.
    stop = None if follow else _once()

    if out is not None:
        _refuse_an_audit_log(out)

    sink: RotatingFileSink | SyslogSink | None = None
    try:
        if out is not None:
            sink = RotatingFileSink(
                out, max_bytes=max_bytes, backup_count=backup_count
            )
        elif syslog is not None:
            sink = SyslogSink(syslog, transport=syslog_transport, msgid=f"audit-{fmt}")
    except SinkError as exc:
        err_console.print(f"[red]✗[/red] {escape(exc)}")
        raise typer.Exit(code=2) from exc

    try:
        try:
            result = follow_entries(
                source=source,
                fmt=fmt,
                out=sink if sink is not None else sys.stdout,
                from_start=from_start or not follow,
                poll_interval=poll_interval,
                stop=stop,
                # A follower is usually killed, so it cannot wait for the summary.
                on_unreadable=_say_unreadable_now if follow else None,
            )
        finally:
            if sink is not None:
                sink.close()
    except SiemExportError as exc:
        err_console.print(f"[red]✗[/red] {escape(exc)}")
        raise typer.Exit(code=2) from exc
    except SinkError as exc:
        # A write, flush or close failed (ENOSPC, the syslog daemon gone):
        # entries from that point on were not delivered.
        err_console.print(
            f"[red]✗[/red] audit sink failed: {escape(str(exc))}; "
            "entries from that point on were not delivered"
        )
        raise typer.Exit(code=2) from exc

    err_console.print(
        f"[dim]streamed {escape(result.entries_emitted)} entr"
        f"{'y' if result.entries_emitted == 1 else 'ies'} "
        f"(source={escape(source)}, format={escape(fmt)}"
        f"{escape(f', {result.rotations} rotation(s)' if result.rotations else '')})[/dim]"
    )
    _say_unreadable(result.unreadable_count, result.unreadable_lines, "stream")
    if result.unterminated_line is not None:
        err_console.print(
            f"[yellow]![/yellow] line {escape(result.unterminated_line)} has no line ending yet "
            "and is not in the stream",
            highlight=False,
            soft_wrap=True,
        )

    if result.chain_errors:
        for error in result.chain_errors:
            err_console.print(f"[red]✗ chain[/red] {escape(error)}")
        err_console.print(
            f"[red]✗ Chain verification FAILED ({escape(result.chain_error_count)} "
            "error(s)) — treat the stream above as tamper-evidence[/red]"
        )
        raise typer.Exit(code=3)


def _once() -> Callable[[], bool]:
    """A ``stop`` predicate that ends the follow loop after one drain."""
    calls = 0

    def _stop() -> bool:
        nonlocal calls
        calls += 1
        return calls > 1

    return _stop
