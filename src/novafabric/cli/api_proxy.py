"""``nova api-proxy`` — transparent LLM API proxy for non-Python clients.

Implements ADR-0026 (Path A — promoted from research note 2026-05-09).
Listens on a TCP port and forwards LLM API calls to an upstream URL,
recording each call into the active capsule's ``model-calls.jsonl``.

Use case: capture Claude Code, Cursor, Continue.dev, custom Node/Go/Rust
agents — anything that talks HTTP to an LLM provider and respects the
standard ``*_BASE_URL`` env vars.

Example::

    # Terminal 1: start the proxy
    nova api-proxy \\
      --capsule-dir .novafabric/runs/<run-id> \\
      --listen 127.0.0.1:8765 \\
      --upstream-url https://api.openai.com

    # Terminal 2: point your client at it
    # (OpenAI clients expect /v1 in the base URL; Anthropic clients add it themselves)
    export OPENAI_BASE_URL=http://127.0.0.1:8765/v1
    node my_agent.js

The proxy is base-URL-override only — no TLS MITM, no local CA. See
ADR-0026 for the full scope and anti-patterns.
"""
from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console

from novafabric.capture.workload_health import ProxyAccounts
from novafabric.cli._markup import safe
from novafabric.cli._path_arg import bind_host_problem, require_local_path
from novafabric.cli._proxy_capsule import (
    is_active_capsule,
    parse_span_id,
    proxy_writer,
    resolve_proxy_capsule,
)
from novafabric.proxy._url import redacted_url, upstream_url_error
from novafabric.proxy.api_proxy import ApiProxy
from novafabric.serve.allowed_hosts import AllowedHostError, resolve_allowed_hosts

_console = Console(emoji=False)


def _parse_listen(spec: str) -> tuple[str, int]:
    if ":" not in spec:
        raise typer.BadParameter(
            f"--listen must be host:port (e.g. 127.0.0.1:8765), got {spec!r}",
            param_hint="'--listen'",
        )
    host, _, port_str = spec.rpartition(":")
    if not host:
        host = "127.0.0.1"
    # Not an OSError when the listener is opened: a traceback, and an empty capsule.
    if (problem := bind_host_problem(host)) is not None:
        raise typer.BadParameter(problem, param_hint="'--listen'")
    try:
        port = int(port_str)
    except ValueError as exc:
        raise typer.BadParameter(
            f"--listen port must be an integer, got {port_str!r}",
            param_hint="'--listen'",
        ) from exc
    if not (0 < port < 65536):
        raise typer.BadParameter(
            f"--listen port must be in 1..65535, got {port}",
            param_hint="'--listen'",
        )
    return host, port


def api_proxy_cmd(
    capsule_dir: Annotated[
        Path | None,
        typer.Option(
            "--capsule-dir",
            help="Active capsule directory. Falls back to $NOVAFABRIC_CAPSULE_DIR.",
        ),
    ] = None,
    listen: Annotated[
        str,
        typer.Option(
            "--listen",
            help="Listener address as host:port (e.g. 127.0.0.1:8765).",
        ),
    ] = "127.0.0.1:8765",
    upstream_url: Annotated[
        str | None,
        typer.Option(
            "--upstream-url",
            help=(
                "Upstream LLM API base URL "
                "(e.g. https://api.openai.com, https://api.anthropic.com)."
            ),
        ),
    ] = None,
    span_id: Annotated[
        str | None,
        typer.Option(
            "--span-id",
            help=(
                "Parent OTel span id (16 hex chars). Falls back to "
                "$NOVAFABRIC_SPAN_ID, then to '0'*16."
            ),
        ),
    ] = None,
    upstream_timeout: Annotated[
        float,
        typer.Option(
            "--upstream-timeout",
            min=0.001,
            max=86_400,
            help=(
                "Timeout in seconds for each upstream read (not the whole call). "
                "Connecting gives up after at most 5s per address."
            ),
        ),
    ] = 60.0,
    allowed_host: Annotated[
        list[str] | None,
        typer.Option(
            "--allowed-host",
            help=(
                "Also answer requests addressed to this host name (no port). "
                "Loopback names and the --listen host are always answered. Repeatable."
            ),
        ),
    ] = None,
) -> None:
    """Transparent LLM API proxy for non-Python clients.

    Forwards requests to an upstream LLM API and records all calls into
    the active capsule. Use with Claude Code, Cursor, or any
    OpenAI-API-compatible client that supports a base URL override.

    Scope: per session (records until the proxy is stopped with Ctrl+C).

    \b
    Examples:
      # Start proxy pointing at Anthropic API
      nova api-proxy --upstream-url https://api.anthropic.com

      # Configure a client to use the proxy
      ANTHROPIC_BASE_URL=http://localhost:8765 claude

      # Use a custom port
      nova api-proxy --upstream-url https://api.openai.com --listen 127.0.0.1:9090
    """
    require_local_path(capsule_dir, "--capsule-dir")
    if not upstream_url:
        raise typer.BadParameter(
            "--upstream-url is required (e.g. https://api.openai.com).",
            param_hint="'--upstream-url'",
        )
    if (problem := upstream_url_error(upstream_url)) is not None:
        raise typer.BadParameter(f"--upstream-url {problem}", param_hint="'--upstream-url'")

    # Every argument is checked before the capsule is created, as in nova mcp-proxy.
    host, port = _parse_listen(listen)
    try:
        # Not resolve_allowed_hosts(None): that reads nova serve's environment.
        allowed = resolve_allowed_hosts(allowed_host) if allowed_host else frozenset()
    except AllowedHostError as exc:
        raise typer.BadParameter(str(exc), param_hint="'--allowed-host'") from exc
    resolved_span = parse_span_id(span_id)

    # Capsule resolution (cli/_proxy_capsule.py): --capsule-dir, else the active
    # capsule of an enclosing capture, else a fresh capsule under the store root
    # NOVAFABRIC_CAPSULE_DIR names, else under $PWD/.novafabric/runs/ — a fresh
    # one is announced.
    cap_dir, auto_allocated = resolve_proxy_capsule(capsule_dir)

    # CapsuleWriter.open() handles mkdir + touch idempotently.
    try:
        writer = proxy_writer(cap_dir)
        writer.open()
    except (OSError, ValueError) as exc:
        typer.echo(f"Error: cannot open capsule {cap_dir}: {exc}", err=True)
        raise typer.Exit(code=2) from exc

    if auto_allocated:
        _console.print(
            f"[dim]Allocated capsule: {safe(cap_dir)}[/dim]"
        )
    _console.print(
        f"[green]nova api-proxy[/green] listening on "
        f"[bold]http://{safe(host)}:{safe(port)}[/bold] → {safe(redacted_url(upstream_url))}"
    )
    _console.print(f"[dim]Recording to: {safe(cap_dir)}[/dim]")

    proxy = ApiProxy(
        listen_host=host,
        listen_port=port,
        upstream_url=upstream_url,
        writer=writer,
        parent_span_id=resolved_span,
        upstream_timeout_s=upstream_timeout,
        allowed_hosts=allowed,
        # Only a capture's own finalisation reads what the proxy accounts for.
        accounts=ProxyAccounts(cap_dir) if is_active_capsule(cap_dir) else None,
    )
    try:
        code = proxy.run()
    except OSError as exc:
        # The port is taken, needs privileges, or the host does not resolve.
        typer.echo(f"Error: cannot listen on {host}:{port}: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    raise typer.Exit(code=code)
