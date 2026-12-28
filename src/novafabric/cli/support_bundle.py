"""``nova support-bundle`` — redacted diagnostics tarball (ADR-0187, experimental)."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Optional

import typer
from rich.console import Console

from novafabric._oneline import question_text
from novafabric.cli._markup import safe
from novafabric.cli._path_arg import require_local_path
from novafabric.support_bundle import BundleNotWritten, PlannedMember, build_support_bundle

console = Console(emoji=False)


def support_bundle_cmd(
    output: Annotated[
        Optional[Path],
        typer.Option(
            "--output",
            "-o",
            help="Output tarball path (default: ./nova-support-bundle-<timestamp>.tar.gz).",
            show_default=False,
        ),
    ] = None,
    log_window_hours: Annotated[
        int,
        typer.Option(
            "--log-window-hours",
            min=0,
            help=(
                "Collect only *.log files modified within this many hours (from "
                "NOVAFABRIC_LOG_DIR or $NOVAFABRIC_HOME/logs); recorded in the manifest."
            ),
        ),
    ] = 24,
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run",
            help="List the files a bundle would hold, then stop. Writes no archive.",
        ),
    ] = False,
    confirm: Annotated[
        bool,
        typer.Option(
            "--confirm",
            help="List the files, then ask before writing the archive (default answer: no).",
        ),
    ] = False,
) -> None:
    """Write a redacted diagnostics tarball for support (experimental, ADR-0187).

    Contains ONLY allowlisted members: MANIFEST.txt (what each file is, why
    it is there, its size and how many placeholders replaced something in
    it), doctor.json, versions.json, env.txt
    (NOVAFABRIC_*/NOVA_* variable names only — never values), health.json,
    config.redacted.yaml (if a server config exists: listed settings only, names
    and free values withheld), the redacted tails of recent logs/*.log files (only if
    you keep logs in NOVAFABRIC_LOG_DIR or $NOVAFABRIC_HOME/logs), and a
    manifest.json with the SHA-256 of every member plus the rule versions.
    No collector reads tokens, keys, capsule payloads, prompts or responses.
    Authorization and cookie header values, Bearer tokens, JSON Web Tokens
    and private-key blocks are redacted too; a symlinked log file is skipped.
    Your home directory becomes ~, your user name after a home, scratch or
    tmp directory becomes [USER], and this host's name as a whole word
    becomes [HOSTNAME] (versions.json is left as is).

    The archive is readable by you only and stays on this computer; nothing is
    uploaded. Redaction is
    pattern-based, so review the files (log text especially) before you
    share it.

    Scope: global (snapshots the whole installation).

    \b
    Examples:
      # Default output name in the current directory
      nova support-bundle

      # Explicit output path
      nova support-bundle -o /tmp/diag.tar.gz

      # See the file list first, without writing anything
      nova support-bundle --dry-run

      # See the file list and decide
      nova support-bundle --confirm
    """
    require_local_path(output, "--output")
    chosen = output is not None
    if output is None:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        output = Path(f"nova-support-bundle-{stamp}.tar.gz")

    def review(planned: list[PlannedMember]) -> bool:
        _print_planned(planned)
        if dry_run:
            return False
        if not confirm:
            return True
        try:
            return typer.confirm(
                f"Write these files to {question_text(output)}?", default=False
            )
        except typer.Abort:  # closed or non-interactive input is a "no"
            return False

    try:
        result = build_support_bundle(
            output, log_window_hours=log_window_hours, review=review, chosen=chosen
        )
    except BundleNotWritten as exc:
        console.print("Nothing was written.")
        raise typer.Exit(0 if dry_run else 1) from exc
    except Exception as exc:  # noqa: BLE001
        console.print(f"[red]Error:[/red] {safe(exc)}")
        raise typer.Exit(1) from exc

    console.print(f"[green]Support bundle written:[/green] {safe(result.path)}")
    console.print(f"[bold]Manifest SHA-256:[/bold] {safe(result.manifest_sha256)}")
    console.print(
        "[yellow]Review before sharing:[/yellow] MANIFEST.txt inside the archive says "
        "what each file is. Redaction is pattern-based; read any logs/ files yourself. "
        "Nothing was uploaded."
    )


def _print_planned(planned: list[PlannedMember]) -> None:
    console.print("[bold]Files in the bundle[/bold]")
    for member in planned:
        replaced = "".join(f", {n} x {p}" for p, n in member.placeholders.items())
        console.print(
            f"  - {question_text(member.name)} ({member.size_bytes} bytes{replaced})",
            markup=False, highlight=False, soft_wrap=True,
        )
