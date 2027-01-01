"""nova mcp — MCP supply-chain risk scanner (E-9) and the evidence server launcher."""
from __future__ import annotations

import json
import unicodedata
from enum import Enum
from pathlib import Path
from typing import Annotated, Any, Optional

import typer
from rich.console import Console
from rich.table import Table

from novafabric.cli._markup import safe as escape
from novafabric.cli._path_arg import require_choice

app = typer.Typer(
    name="mcp",
    help="Scan MCP servers for supply-chain risks; serve local capsule evidence over MCP.",
)


class ScanThreshold(str, Enum):
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"


console = Console(emoji=False)  # a ":name:" in a manifest value stays text
err_console = Console(emoji=False, stderr=True)


def _shown(value: str) -> str:
    """*value*, taken from a manifest, as plain text that cannot leave its line.

    Control, format, line-separator and surrogate characters are written as
    escapes, and Rich markup is not interpreted.
    """
    visible = "".join(
        char.encode("unicode_escape").decode()
        if unicodedata.category(char) in {"Cc", "Cf", "Cs", "Zl", "Zp"}
        else char
        for char in value
    )
    return escape(visible)


def _print_incomplete(reasons: list[str]) -> None:
    for reason in reasons:
        console.print(f"[yellow]Scan incomplete:[/yellow] {escape(reason)}", soft_wrap=True)


@app.command("scan")
def scan_cmd(
    manifest: Annotated[
        Path,
        typer.Argument(help="Path to MCP server manifest (JSON or YAML)."),
    ],
    threshold: Annotated[
        ScanThreshold,
        typer.Option("--threshold", help="Minimum severity to fail on."),
    ] = ScanThreshold.HIGH,
) -> None:
    """Scan an MCP server manifest for OWASP LLM supply-chain risks.

    Matches each tool's text and schema against fixed rules: prompt-injection
    phrases, external URLs, code execution and excessive agency. Reads a
    manifest's top-level `tools` or a tools/list response's `result.tools`.
    Exits 0 if no findings at or above the threshold,
    1 if there are some, and 2 when the document has no tools list to scan or
    only part of it could be scanned (more pages, or a schema nested too deep)
    and that part has no such findings. This command reads the file; it does
    not contact a server or fetch further pages.

    Scope: single manifest file.

    \b
    Examples:
      nova mcp scan path/to/mcp-manifest.json
      nova mcp scan path/to/mcp-manifest.yaml --threshold MEDIUM
    """
    from novafabric.mcp_scanner.models import RiskSeverity  # noqa: F401
    from novafabric.mcp_scanner.scanner import ManifestError, RiskScanner

    if not manifest.exists():
        err_console.print(f"[red]File not found:[/red] {escape(manifest)}")
        raise typer.Exit(2)

    try:
        report = RiskScanner().scan_file(manifest)
    except ManifestError as exc:
        err_console.print(f"[red]Not scanned:[/red] {escape(str(exc))}", soft_wrap=True)
        raise typer.Exit(2) from None

    _severity_rank = {"CRITICAL": 4, "HIGH": 3, "MEDIUM": 2, "LOW": 1, "INFO": 0}
    threshold_rank = _severity_rank.get(threshold.upper(), 3)
    fail = any(
        _severity_rank.get(f.severity.value, 0) >= threshold_rank
        for tool in report.tools
        for f in tool.findings
    )

    table = Table(title=f"MCP Risk Scan: {_shown(report.server_name)}", show_header=True)
    table.add_column("Tool")
    table.add_column("Category")
    table.add_column("Severity")
    table.add_column("Message")

    for tool in report.tools:
        for finding in tool.findings:
            style = {
                "CRITICAL": "red bold",
                "HIGH": "red",
                "MEDIUM": "yellow",
                "LOW": "blue",
                "INFO": "dim",
            }.get(finding.severity.value, "")
            table.add_row(
                _shown(finding.tool_name),
                finding.category.value,
                finding.severity.value,
                _shown(finding.message),  # may quote the manifest
                style=style,
            )

    console.print(table)
    console.print(f"\nTools scanned: {len(report.tools)}")
    console.print(f"Overall risk level: [bold]{escape(report.overall_risk_level)}[/bold]")
    console.print(f"Total findings: {escape(report.total_findings)}")
    _print_incomplete(report.incomplete)

    if fail:
        raise typer.Exit(1)
    if report.incomplete:
        raise typer.Exit(2)


@app.command("risk-report")
def risk_report_cmd(
    manifest: Annotated[
        Path,
        typer.Argument(help="Path to MCP server manifest (JSON or YAML)."),
    ],
    format: Annotated[
        str,
        typer.Option("--format", help="Output format: rich|json."),
    ] = "rich",
) -> None:
    """Generate a structured OWASP LLM risk report for an MCP server manifest.

    Scope: single manifest file.

    \b
    Examples:
      nova mcp risk-report path/to/mcp-manifest.json
      nova mcp risk-report path/to/mcp-manifest.json --format json
    """
    from novafabric.mcp_scanner.scanner import ManifestError, RiskScanner

    require_choice(format, "--format", ("rich", "json"))
    if not manifest.exists():
        err_console.print(f"[red]File not found:[/red] {escape(manifest)}")
        raise typer.Exit(2)

    try:
        report = RiskScanner().scan_file(manifest)
    except ManifestError as exc:
        err_console.print(f"[red]Not scanned:[/red] {escape(str(exc))}", soft_wrap=True)
        raise typer.Exit(2) from None

    if format == "json":
        print(json.dumps(report.model_dump_report(), indent=2))
        return

    # soft_wrap: Rich must not break a long manifest value into report-like lines.
    console.print(
        f"\n[bold]MCP Risk Report — {_shown(report.server_name)}[/bold]", soft_wrap=True
    )
    console.print(f"Overall risk level: [bold]{escape(report.overall_risk_level)}[/bold]")
    console.print(f"Total tools scanned: {len(report.tools)}")
    console.print(f"Total findings: {escape(report.total_findings)}")
    _print_incomplete(report.incomplete)

    for tool in report.tools:
        if not tool.findings:
            continue
        console.print(
            f"\n  Tool: [cyan]{_shown(tool.tool_name)}[/cyan] (score {tool.risk_score:.1f})",
            soft_wrap=True,
        )
        for f in tool.findings:
            console.print(
                f"    [{escape(f.severity.value)}] {escape(f.category.value)} — "
                f"{_shown(f.message)}"
            )
            console.print(f"      Evidence: {_shown(f.evidence)}", soft_wrap=True)


@app.command(
    "serve",
    context_settings={
        "allow_extra_args": True,
        "ignore_unknown_options": True,
        # `-h` would otherwise pass through to the server's argparse help.
        "help_option_names": ["-h", "--help"],
    },
)
def serve_cmd(
    ctx: typer.Context,
    scope: Annotated[
        Optional[list[str]],
        typer.Option(
            "--scope",
            metavar="DIR",
            help=(
                "A directory whose direct child directories are capsules (for example "
                "~/.novafabric/capsules). Repeat for more than one (at most 16). "
                "Required: there is no default scope."
            ),
            show_default=False,
        ),
    ] = None,
    call_timeout: Annotated[
        Optional[str],
        typer.Option(
            "--call-timeout",
            metavar="SECONDS",
            help=(
                "Wall-clock limit of one tool call, in seconds (default 60, at most 3600). "
                "A call over the limit is answered with a 'timeout' error and its result "
                "is discarded."
            ),
            show_default=False,
        ),
    ] = None,
) -> None:
    """Run the read-only MCP evidence server over stdio (experimental).

    An MCP client starts this command and talks newline-delimited JSON-RPC on
    its stdin/stdout. stdout carries protocol messages only; warnings and errors
    go to stderr. It lists, summarizes and verifies the Run Capsules directly
    under the --scope directories, and never writes, runs a subprocess, opens
    the network or returns prompt or response content.

    Same server as `python -m novafabric.mcp.evidence_server`: the arguments
    are handed to it unchanged and validated there. Exits 0 when the client
    closes stdin, 2 on a bad or missing --scope.

    \b
    Examples:
      nova mcp serve --scope /abs/path/to/capsules
      uvx novafabric mcp serve --scope /abs/path/to/capsules
    """
    # Imported here so `nova --help` and every other command never load the server.
    from novafabric.mcp.evidence_server import main as evidence_server_main

    argv = [arg for directory in scope or [] for arg in ("--scope", directory)]
    if call_timeout is not None:
        argv += ["--call-timeout", call_timeout]
    raise typer.Exit(evidence_server_main([*argv, *ctx.args], prog="nova mcp serve"))


card_app = typer.Typer(
    name="card",
    help="SEP-1649 MCP Server Card — the discovery document at /.well-known/mcp.json.",
    no_args_is_help=True,
)
app.add_typer(card_app, name="card")


@card_app.command("show")
def card_show(
    base_url: Annotated[
        Optional[str],
        typer.Option(
            "--base-url",
            help="Public base URL to advertise (default: derived from server config).",
        ),
    ] = None,
    json_out: Annotated[
        bool, typer.Option("--json", help="Emit the card as JSON.")
    ] = False,
) -> None:
    """Print the Server Card `nova serve` would publish (NF-039, SEP-1649).

    Generated from the live server configuration, never hand-written: a
    discovery document that has drifted from what the server actually does is
    worse than none, because a client trusts it precisely for being
    authoritative.

    \b
    Examples:
      nova mcp card show
      nova mcp card show --json --base-url https://nova.example.com
    """
    import json as _json

    from novafabric.mcp.servercard import live_server_card, server_card_record

    card = live_server_card(base_url)
    payload = server_card_record(card)

    if json_out:
        typer.echo(_json.dumps(payload, indent=2))
        return
    typer.echo(f"name:            {card.name}")
    typer.echo(f"protocolVersion: {card.protocolVersion}")
    typer.echo(f"auth:            {card.auth.type}"
               + (f" (issuer={card.auth.issuer})" if card.auth.issuer else ""))
    typer.echo(f"capabilities:    {', '.join(sorted(card.capabilities))}")
    for endpoint in card.endpoints:
        typer.echo(f"endpoint:        {endpoint.transport} {endpoint.url}")


@card_app.command("validate")
def card_validate(
    target: Annotated[
        str,
        typer.Argument(help="Path to a Server Card JSON file, or an http(s) URL."),
    ],
    json_out: Annotated[bool, typer.Option("--json", help="Emit the result as JSON.")] = False,
) -> None:
    """Validate a Server Card against SEP-1649 (NF-039 R8).

    Strict about structure, permissive about unknown keys: SEP-1649 is an
    evolving format, so an unrecognised field is forward-compatibility rather
    than an error — but a missing required field means a client cannot rely on
    the document, which is the one thing it exists to be.

    \b
    Examples:
      nova mcp card validate card.json
      nova mcp card validate https://nova.example.com/.well-known/mcp.json
    """
    import json as _json
    from pathlib import Path as _Path

    from novafabric.mcp.servercard import (
        ServerCardValidationError,
        server_card_check,
        validate_server_card,
    )

    if target.startswith(("http://", "https://")):
        try:
            import urllib.request  # noqa: PLC0415

            with urllib.request.urlopen(target, timeout=10) as response:  # noqa: S310
                document = _json.loads(response.read().decode("utf-8"))
        except Exception as exc:  # noqa: BLE001
            typer.echo(f"Error: could not fetch {target}: {exc}", err=True)
            raise typer.Exit(code=2) from exc
    else:
        path = _Path(target)
        if not path.is_file():
            typer.echo(f"Error: no such file: {target}", err=True)
            raise typer.Exit(code=2)
        try:
            document = _json.loads(path.read_text())
        except (OSError, ValueError) as exc:
            typer.echo(f"Error: could not read {target}: {exc}", err=True)
            raise typer.Exit(code=2) from exc

    if json_out:
        record = server_card_check(document)
        typer.echo(_json.dumps(record, indent=2))
        if not record["valid"]:
            raise typer.Exit(code=1)
        return

    try:
        card = validate_server_card(document)
    except ServerCardValidationError as exc:
        typer.echo(f"✗ invalid Server Card: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    typer.echo(f"✓ valid SEP-1649 Server Card — {card.name} ({card.protocolVersion})")


def _vector_problem(vector: Any) -> str | None:
    """Why *vector* cannot be run as a conformance vector, or ``None``."""
    if not isinstance(vector, dict):
        return "malformed: the vector is not a JSON object"
    messages = vector.get("messages", [])
    if not isinstance(messages, list) or not all(
        isinstance(leg, dict)
        and isinstance(leg.get("message"), dict)
        and isinstance(leg.get("direction"), str)
        for leg in messages
    ):
        return "malformed: each of 'messages' needs a 'message' object and a 'direction'"
    expect = vector.get("expect", {})
    if not isinstance(expect, dict):
        return "malformed: 'expect' is not an object"
    forbidden = expect.get("no_raw_values", [])
    if not isinstance(forbidden, list) or not all(isinstance(v, str) for v in forbidden):
        return "malformed: 'no_raw_values' is not a list of strings"
    # A vector with nothing to compare would pass having checked nothing.
    compared = ("record_count", "rounds", "directions", "distinct_exchange_ids")
    switches = ("shared_exchange_id", "tasks_extension_present", "no_raw_values")
    if not (any(k in expect for k in compared) or any(expect.get(k) for k in switches)):
        return "asserts nothing: 'expect' names no check"
    return None


@app.command("conformance")
def mcp_conformance(
    vectors_dir: Annotated[
        Path,
        typer.Argument(
            help="Directory of MCP conformance vector JSON files.",
            exists=True,
            file_okay=False,
        ),
    ],
    json_out: Annotated[
        bool, typer.Option("--json", help="Emit the results as JSON.")
    ] = False,
) -> None:
    """Replay MCP conformance vectors and assert wire compatibility (NF-038 R9).

    Each vector pins a wire behaviour of MCP 2026-07-28 against the capture
    shape it must produce, so a spec drift fails loudly here rather than
    surfacing as silently-wrong evidence later.

    Exits 1 if any vector fails.

    \b
    Examples:
      nova mcp conformance tests/mcp_conformance/vectors/
      nova mcp conformance tests/mcp_conformance/vectors/ --json
    """
    import json as _json

    from novafabric.mcp.exchanges import TASKS_EXTENSION_KEY, ExchangeTracker

    results: list[dict[str, Any]] = []
    for path in sorted(vectors_dir.glob("*.json")):
        try:
            vector = _json.loads(path.read_text())
        except (OSError, ValueError) as exc:
            results.append({"vector": path.name, "ok": False, "error": str(exc)})
            continue

        problem = _vector_problem(vector)
        if problem is not None:
            results.append({"vector": path.name, "ok": False, "failures": [problem]})
            continue

        tracker = ExchangeTracker()
        records = []
        for leg in vector.get("messages", []):
            records.extend(tracker.observe_all(
                leg["message"],
                direction=leg["direction"],
                protocol_version=vector.get("protocol_version"),
            ))

        expect = vector.get("expect", {})
        failures: list[str] = []
        if "record_count" in expect and len(records) != expect["record_count"]:
            failures.append(
                f"record_count {len(records)} != {expect['record_count']}"
            )
        if "rounds" in expect and [r["round"] for r in records] != expect["rounds"]:
            failures.append("round structure drifted")
        if "directions" in expect and (
            [r["direction"] for r in records] != expect["directions"]
        ):
            failures.append("leg directions drifted")
        if expect.get("shared_exchange_id") and (
            len({r["mcp_exchange_id"] for r in records}) != 1
        ):
            failures.append("legs split across multiple exchange ids")
        if "distinct_exchange_ids" in expect and (
            len({r["mcp_exchange_id"] for r in records})
            != expect["distinct_exchange_ids"]
        ):
            failures.append("wrong number of distinct exchanges")
        if expect.get("tasks_extension_present") and not any(
            TASKS_EXTENSION_KEY in (r.get("extensions") or {}) for r in records
        ):
            failures.append("Tasks extension dropped")
        blob = _json.dumps(records)
        for forbidden in expect.get("no_raw_values", []):
            if forbidden in blob:
                failures.append(f"raw value leaked: {forbidden!r}")

        results.append(
            {
                "vector": path.name,
                "name": vector.get("name", path.stem),
                "ok": not failures,
                "failures": failures,
                # Printed on failure so the reader learns what broke in the
                # product, not merely which assertion tripped.
                "why": vector.get("why", ""),
            }
        )

    passed = sum(1 for r in results if r["ok"])
    failed = len(results) - passed

    if json_out:
        typer.echo(_json.dumps({"passed": passed, "failed": failed, "results": results}, indent=2))
    else:
        for result in results:
            mark = "✓" if result["ok"] else "✗"
            typer.echo(f"{mark} {result.get('name', result['vector'])}")
            for failure in result.get("failures", []) or []:
                typer.echo(f"    {failure}")
            if not result["ok"] and result.get("why"):
                typer.echo(f"    why this matters: {result['why']}")
        typer.echo(f"\n{passed} passed, {failed} failed")

    if not results:
        typer.echo("Error: no vectors found — a suite with no vectors proves nothing.", err=True)
        raise typer.Exit(code=2)
    if failed:
        raise typer.Exit(code=1)
