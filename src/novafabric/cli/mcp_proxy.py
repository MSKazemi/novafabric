"""``nova mcp-proxy`` — transparent proxy for uninstrumented MCP clients.

Implements ADR-0015 §Secondary capture path. Two transport modes:

* **stdio** (default) — spawns an upstream MCP server as a subprocess.
* **HTTP** (v0.6.3 / C-3.4) — listens on a TCP port and forwards
  HTTP POST + SSE to an upstream HTTP MCP server.

Stdio example (Claude Desktop ``claude_desktop_config.json``)::

    {
      "mcpServers": {
        "filesystem": {
          "command": "nova",
          "args": ["mcp-proxy",
                   "--capsule-dir", "/path/to/.novafabric/runs/01HX...",
                   "--",
                   "npx", "-y", "@modelcontextprotocol/server-filesystem", "/tmp"]
        }
      }
    }

HTTP example::

    nova mcp-proxy \\
      --capsule-dir /path/to/.novafabric/runs/01HX... \\
      --listen 127.0.0.1:8765 \\
      --upstream-url http://upstream-mcp.internal:9000/mcp
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Annotated

import typer

from novafabric.capture.capsule import CapsuleWriter
from novafabric.cli._path_arg import bind_host_problem, require_local_path
from novafabric.cli._proxy_capsule import parse_span_id, proxy_writer, resolve_proxy_capsule
from novafabric.proxy._url import upstream_url_error
from novafabric.proxy.mcp_proxy import (
    DEFAULT_UPSTREAM_TIMEOUT_S,
    MCPHttpProxy,
    MCPProxy,
)
from novafabric.serve.allowed_hosts import AllowedHostError, resolve_allowed_hosts


def _parse_listen(spec: str) -> tuple[str, int]:
    """Parse ``host:port`` (or just ``:port``). Raises BadParameter on
    malformed input."""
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


def _open_writer(cap_dir: Path) -> CapsuleWriter:
    """Open the capsule at *cap_dir*; a path that cannot be one is a usage error."""
    try:
        writer = proxy_writer(cap_dir)
    except ValueError as exc:
        raise typer.BadParameter(
            f"{str(cap_dir)!r} does not name a capsule directory "
            "(give a path whose last component is the capsule, e.g. .novafabric/runs/01HX...)",
            param_hint="'--capsule-dir'",
        ) from exc
    try:
        writer.open()  # idempotent mkdir + touch
    except OSError as exc:
        typer.echo(f"Error: cannot open capsule {cap_dir}: {exc}", err=True)
        raise typer.Exit(code=2) from exc
    return writer


def mcp_proxy_cmd(
    ctx: typer.Context,
    command: Annotated[
        list[str] | None,
        typer.Argument(
            help=(
                "Stdio mode: upstream MCP server command line, e.g. "
                "'npx -y @modelcontextprotocol/server-filesystem /tmp'. "
                "Omit when --listen is set."
            )
        ),
    ] = None,
    capsule_dir: Annotated[
        Path | None,
        typer.Option(
            "--capsule-dir",
            help="Active capsule directory. Falls back to $NOVAFABRIC_CAPSULE_DIR.",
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
    listen: Annotated[
        str | None,
        typer.Option(
            "--listen",
            help=(
                "HTTP mode: bind a TCP listener at host:port (e.g. "
                "127.0.0.1:8765). When set, --upstream-url is required "
                "and the trailing COMMAND is ignored."
            ),
        ),
    ] = None,
    upstream_url: Annotated[
        str | None,
        typer.Option(
            "--upstream-url",
            help=(
                "HTTP mode: upstream MCP server URL, requested exactly as given "
                "(e.g. http://localhost:9000/mcp). Required with --listen."
            ),
        ),
    ] = None,
    upstream_timeout: Annotated[
        float | None,
        typer.Option(
            "--upstream-timeout",
            min=0.001,
            max=86_400,
            help=(
                "HTTP mode: timeout in seconds for each upstream read, not the whole call "
                f"(default: {DEFAULT_UPSTREAM_TIMEOUT_S:g}). "
                "Connecting gives up after at most 5s per address; a message that "
                "expects no reply waits at most 60s."
            ),
        ),
    ] = None,
    allowed_host: Annotated[
        list[str] | None,
        typer.Option(
            "--allowed-host",
            help=(
                "HTTP mode: also answer requests addressed to this host name (no port). "
                "Loopback names and the --listen host are always answered. Repeatable."
            ),
        ),
    ] = None,
) -> None:
    """Transparent MCP stdio proxy that records tool exchanges into the active capsule.

    Two transport modes:
      Stdio (default)  Spawns the upstream MCP server as a child process.
      HTTP             Listens on a TCP port (--listen) and forwards to --upstream-url.

    Scope: per session (records until the MCP server exits).

    \b
    Examples:
      # Stdio mode: wrap the filesystem MCP server
      nova mcp-proxy -- npx @modelcontextprotocol/server-filesystem .

      # HTTP mode: forward to an upstream MCP server
      nova mcp-proxy --listen 127.0.0.1:8765 --upstream-url http://upstream:9000/mcp

      # Record into a specific capsule directory
      nova mcp-proxy --capsule-dir .novafabric/runs/01HX... -- python my_mcp_server.py
    """
    require_local_path(capsule_dir, "--capsule-dir")
    # Capsule resolution (cli/_proxy_capsule.py): --capsule-dir, else the active
    # capsule of an enclosing capture, else a fresh capsule under the store root
    # NOVAFABRIC_CAPSULE_DIR names, else under $PWD/.novafabric/runs/.
    # Every argument is checked before the capsule is created: a refused invocation
    # used to leave an empty capsule behind (in the store root, when
    # NOVAFABRIC_CAPSULE_DIR names one).
    resolved_span = parse_span_id(span_id)

    # HTTP mode dispatch.
    if listen is None and upstream_url is not None:
        raise typer.BadParameter(
            "--upstream-url is only read with --listen (HTTP mode).",
            param_hint="'--upstream-url'",
        )
    if listen is None and upstream_timeout is not None:
        raise typer.BadParameter(
            "--upstream-timeout is only read with --listen (HTTP mode).",
            param_hint="'--upstream-timeout'",
        )
    if listen is not None:
        if not upstream_url:
            raise typer.BadParameter(
                "--upstream-url is required when --listen is set.",
                param_hint="'--upstream-url'",
            )
        if (problem := upstream_url_error(upstream_url)) is not None:
            raise typer.BadParameter(
                f"--upstream-url {problem}", param_hint="'--upstream-url'"
            )
        if command or ctx.args:
            raise typer.BadParameter(
                "COMMAND must be empty when --listen is set "
                "(stdio mode and HTTP mode are mutually exclusive).",
                param_hint="'COMMAND'",
            )
        host, port = _parse_listen(listen)
        try:
            # Not resolve_allowed_hosts(None): that reads nova serve's environment.
            allowed = resolve_allowed_hosts(allowed_host) if allowed_host else frozenset()
        except AllowedHostError as exc:
            raise typer.BadParameter(str(exc), param_hint="'--allowed-host'") from exc
        cap_dir, _ = resolve_proxy_capsule(capsule_dir)
        http_proxy = MCPHttpProxy(
            listen_host=host,
            listen_port=port,
            upstream_url=upstream_url,
            writer=_open_writer(cap_dir),
            parent_span_id=resolved_span,
            upstream_timeout_s=(
                DEFAULT_UPSTREAM_TIMEOUT_S if upstream_timeout is None else upstream_timeout
            ),
            allowed_hosts=allowed,
        )
        try:
            code = http_proxy.run()
        except OSError as exc:
            # The port is taken, needs privileges, or the host does not resolve.
            typer.echo(f"Error: cannot listen on {host}:{port}: {exc}", err=True)
            raise typer.Exit(code=1) from exc
        raise typer.Exit(code=code)

    # Stdio mode (default — preserves v0.5.x behavior).
    upstream_cmd = list(command or []) + list(ctx.args)
    if not upstream_cmd:
        raise typer.BadParameter(
            "COMMAND is required (the upstream MCP server) in stdio mode. "
            "Use --listen + --upstream-url for HTTP mode.",
            param_hint="'COMMAND'",
        )

    cap_dir, _ = resolve_proxy_capsule(capsule_dir)
    proxy = MCPProxy(
        upstream_cmd=upstream_cmd,
        writer=_open_writer(cap_dir),
        parent_span_id=resolved_span,
        client_in=sys.stdin.buffer,
        client_out=sys.stdout.buffer,
    )
    try:
        code = proxy.run()
    except OSError as exc:
        # Raised by spawning the upstream, before any message crossed the proxy.
        # Exit codes as a shell gives them: 127 not found, 126 not executable (no
        # permission, or a file the system cannot run). Only a failed spawn names a file.
        if exc.filename is None and not isinstance(exc, (FileNotFoundError, PermissionError)):
            raise
        typer.echo(f"Error: cannot start the upstream MCP server {upstream_cmd[0]!r}: {exc}",
                   err=True)
        raise typer.Exit(code=127 if isinstance(exc, FileNotFoundError) else 126) from exc
    raise typer.Exit(code=code)
