"""`nova serve --experimental` — Typer command for the local dashboard.

Per ADR-0027, this is opt-in (requires `pip install novafabric[serve]` for
fastapi + uvicorn) and gated behind --experimental (mandatory flag).
"""

from __future__ import annotations

import os
import socket
import sys
import threading
import time
import webbrowser
from enum import Enum
from pathlib import Path
from typing import Annotated, Any

import typer
from rich.console import Console
from rich.panel import Panel

from novafabric._command_line import nova_command
from novafabric._paths import default_capsule_dir
from novafabric.cli._extras import rich_install_command
from novafabric.cli._markup import safe
from novafabric.cli._markup import safe as escape
from novafabric.cli._path_arg import (
    bind_host_problem,
    non_empty_path,
    require_directory,
    require_local_path,
    require_sqlite_database,
    unlistable_directory_problem,
)
from novafabric.cli._port import EXIT_PORT_IN_USE, address_in_use

console = Console(emoji=False)

_EXPERIMENTAL_BANNER = """\
[bold yellow]nova serve is EXPERIMENTAL.[/bold yellow]

This dashboard:
  • is opt-in (it starts only with `--experimental`),
  • {reach},
  • requires a session token on /api/* routes (reused across restarts),
  • is NOT read-only: that token (scope `admin`, ADR-0228) can delete runs,
    erase PII, bypass a seal and assign roles — guard it like a root password.

Schemas, endpoints, and behaviour may change. The CLI remains canonical —
every dashboard view surfaces the equivalent `nova` command.
"""

#: Hosts ``nova serve`` binds without ``--insecure``. Anything else exposes the
#: shared admin-scope token beyond this machine (ADR-0230), so it is refused.
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


#: The port ``nova serve`` binds, and ``--new-link`` looks at, without ``--port``.
DEFAULT_PORT = 4321


class LinkScope(str, Enum):
    """What ``--new-link --scope`` can limit a link to (``link_files.LINK_SCOPES``)."""

    read = "read"
    operate = "operate"


def _reach(host: str) -> str:
    """Who can connect to *host*, for the start banner."""
    if host in LOOPBACK_HOSTS:
        return "answers this machine only (localhost)"
    return (
        f"listens on {safe(host)}, not only on localhost: any machine that reaches\n"
        "    this address can use it with the token"
    )


def _url_host(host: str) -> str:
    """*host* as it goes in a URL: an IPv6 literal is bracketed (``[::1]``)."""
    return f"[{host}]" if ":" in host and not host.startswith("[") else host


def non_loopback_bind_refused(host: str, *, insecure: bool) -> bool:
    """True when ``nova serve`` refuses to start on *host* (exit 2).

    The single source of the bind policy: the command below applies it, and the
    Helm chart's render-time guard is tested against it (M4), so a chart value
    can never render a dashboard pod that this policy refuses to start.
    """
    return host not in LOOPBACK_HOSTS and not insecure


def serve_cmd(
    experimental: Annotated[
        bool,
        typer.Option(
            "--experimental",
            help="Required. Acknowledges this is an experimental subcommand.",
        ),
    ] = False,
    host: Annotated[
        str,
        typer.Option(
            "--host",
            help="Interface to bind to. Localhost only by default.",
        ),
    ] = "127.0.0.1",
    port: Annotated[
        int,
        typer.Option(
            "--port",
            min=0,
            max=65535,
            help="TCP port for the HTTP server.",
        ),
    ] = DEFAULT_PORT,
    capsule_dir: Annotated[
        Path | None,
        typer.Option(
            "--capsule-dir",
            file_okay=False,
            parser=non_empty_path,
            help=(
                "Directory of capsules to browse. Defaults to where `nova capture` "
                "writes: $NOVAFABRIC_CAPSULE_DIR, else $NOVAFABRIC_HOME/capsules."
            ),
        ),
    ] = None,
    db_path: Annotated[
        Path | None,
        typer.Option(
            "--db-path",
            dir_okay=False,
            help="Registry/lineage SQLite path. Defaults to $NOVAFABRIC_DB_PATH, "
                 "else $NOVAFABRIC_HOME/registry.db (~/.novafabric/registry.db when "
                 "NOVAFABRIC_HOME is unset). The startup panel prints the resolved path.",
        ),
    ] = None,
    no_browser: Annotated[
        bool,
        typer.Option("--no-browser", help="Don't auto-open a browser."),
    ] = False,
    insecure: Annotated[
        bool,
        typer.Option(
            "--insecure",
            help="Allow non-localhost binds. Dangerous; not for daily use.",
            hidden=True,
        ),
    ] = False,
    topology: Annotated[
        bool,
        typer.Option(
            "--topology",
            help="Enable live topology dashboard (Louvain cluster view + TDP WebSocket).",
        ),
    ] = False,
    tv5: Annotated[
        bool,
        typer.Option(
            "--tv5",
            help="Enable experimental 3D topology view (TV-5). Implied by --topology.",
        ),
    ] = False,
    console_read: Annotated[
        bool,
        typer.Option(
            "--console-read",
            help="Mount the console's read operations, POST /api/console/read/* (experimental).",
        ),
    ] = False,
    topology_louvain_resolution: Annotated[
        float | None,
        typer.Option(
            "--topology-louvain-resolution",
            help="Louvain clustering resolution for the topology view. Lower values "
            "merge into fewer/larger clusters; higher values split further. "
            "Default 1.0 (or NOVA_TOPOLOGY_LOUVAIN_RESOLUTION).",
        ),
    ] = None,
    tls_cert: Annotated[
        Path | None,
        typer.Option(
            "--tls-cert",
            help="Serve HTTPS with this certificate (PEM). Requires --tls-key. "
            "ADR-0241: first-party TLS; the reverse-proxy posture remains "
            "supported. Also NOVA_TLS_CERT_PATH.",
        ),
    ] = None,
    tls_key: Annotated[
        Path | None,
        typer.Option(
            "--tls-key",
            help="Private key (PEM) for --tls-cert; must be chmod 600. "
            "Also NOVA_TLS_KEY_PATH.",
        ),
    ] = None,
    max_diff_calls: Annotated[
        int | None,
        typer.Option(
            "--max-diff-calls",
            min=1,
            help="Largest comparison GET /api/diff answers, in model-call and tool-call "
            "records of both runs together; a larger one is refused with 413. "
            "GET /api/runs/{id} holds one run to the --max-diff limits too. "
            "Default (or NOVA_SERVE_MAX_DIFF_CALLS): none on a local server, 100000 on a "
            "shared server (other bind, OIDC, a listed host or a proxied request). "
            "`nova diff` is not held to it.",
        ),
    ] = None,
    max_diff_bytes: Annotated[
        int | None,
        typer.Option(
            "--max-diff-bytes",
            min=1,
            help="Largest comparison GET /api/diff answers, in bytes of both runs' "
            "model-call and tool-call files (GET /api/runs/{id}: the run's record files); "
            "a larger one is refused with 413. A paged read of a run (limit or offset) "
            "is refused above ten times this, never answered short. "
            "Default (or NOVA_SERVE_MAX_DIFF_BYTES): none on a local server, 60000000 on a "
            "shared server (other bind, OIDC, a listed host or a proxied request). "
            "`nova diff` is not held to it.",
        ),
    ] = None,
    max_diff_values: Annotated[
        int | None,
        typer.Option(
            "--max-diff-values",
            min=1,
            help="Most values GET /api/diff parses for one comparison (in JSON each { or [ "
            "counts two and each , or : one; each YAML value counts eight); more is a 413. "
            "Default (or NOVA_SERVE_MAX_DIFF_VALUES): none on a local server, 2400000 on "
            "a shared server. `nova diff` is not held to it.",
        ),
    ] = None,
    max_diff_depth: Annotated[
        int | None,
        typer.Option(
            "--max-diff-depth",
            min=1,
            help="Deepest nesting GET /api/diff parses; deeper is a 413. Default (or "
            "NOVA_SERVE_MAX_DIFF_DEPTH): none on a local server, 100 on a shared one.",
        ),
    ] = None,
    max_diff_manifest_bytes: Annotated[
        int | None,
        typer.Option(
            "--max-diff-manifest-bytes",
            min=1,
            help="Largest capsule.yaml or env.lock GET /api/diff and GET /api/runs/{id} "
            "read; larger is a 413. Default (or NOVA_SERVE_MAX_DIFF_MANIFEST_BYTES): none "
            "on a local server, 4000000 on a shared one.",
        ),
    ] = None,
    allowed_host: Annotated[
        list[str] | None,
        typer.Option(
            "--allowed-host",
            help="Also answer requests whose Host header is this name or IP address "
            "(repeatable; exact match, any port, no wildcards). A reverse proxy that "
            "keeps the public Host needs it. Only loopback names are answered by "
            "default. Also NOVAFABRIC_SERVE_ALLOWED_HOSTS (comma-separated).",
        ),
    ] = None,
    max_diff_concurrency: Annotated[
        int | None,
        typer.Option(
            "--max-diff-concurrency",
            min=1,
            help="Most GET /api/diff requests answered at once; a further one is refused "
            "with 503 and Retry-After. Default (or NOVA_SERVE_MAX_DIFF_CONCURRENCY): none "
            "on a loopback bind, 2 on a shared server. `nova diff` is not held to it.",
        ),
    ] = None,
    new_link: Annotated[
        bool,
        typer.Option(
            "--new-link",
            help="Print a new single-use dashboard link for the server already running "
            "on --port, then exit; nothing is started. With --topology, also a topology "
            "link. Use the server's NOVAFABRIC_HOME.",
        ),
    ] = False,
    scope: Annotated[
        LinkScope | None,
        typer.Option(
            "--scope",
            help="With --new-link: the link's session holds only this scope, through a "
            "token issued for it (revoke that token to end it). Without --scope a "
            "link holds admin.",
        ),
    ] = None,
    end_sessions: Annotated[
        bool,
        typer.Option(
            "--end-sessions",
            help="End every dashboard session and unused link of the server that uses "
            "this NOVAFABRIC_HOME, without restarting it, revoke the tokens of scoped "
            "links and of topology viewers, then exit. The server closes the event "
            "streams and WebSockets those sessions opened at its next re-check (within "
            "15 seconds by default). Other tokens stay valid.",
        ),
    ] = False,
) -> None:
    """Start the local dashboard.

    Binds to 127.0.0.1 unless --host names another address, which needs
    --insecure. Requires --experimental and the
    'novafabric\\[serve]' extra (`pip install 'novafabric\\[serve]'`).

    Not read-only: Layer B mutations (register, promote, redact, export)
    ship, and each is confirm-gated and audit-logged. The summary line said
    "read-only" until v0.102.0, which stopped being true at v0.8.

    Authorization (ADR-0228): every route carries a scope --- read, operate,
    admin, or the orthogonal audit. The .serve-token holds admin, so a
    single-user run is unchanged; mint a narrower credential through
    POST /api/admin/tokens with {"scope": "read"} to grant a colleague
    visibility without the power to erase evidence.

    Paths: a server-side path named in a request is confined. Writes may
    target only $NOVAFABRIC_HOME/exports and the evidence directory. Reads may
    also use $NOVAFABRIC_HOME and --capsule-dir. List any other directory in
    NOVAFABRIC_SERVE_PATH_ROOTS (absolute paths, ':'-separated).

    Promotion into production from the dashboard is gated like
    `nova promote direct` (ADR-0312): it needs an explicit policy allow.

    Tenancy (ADR-0229): single-tenant by default. Multi-tenant mode
    (NOVAFABRIC_SERVE_TENANCY=multi) is refused while any store this server
    reads cannot answer a tenant-scoped question (the runs index, lineage, the
    knowledge graph, the audit and events logs and others, all named in the
    refusal) -- serving them would return one tenant's evidence to another.
    `nova server` is single-tenant today too: run a separate deployment for
    each tenant. `GET /api/doctor` reports the posture of every store.

    Scope: run-time (long-running server process).

    \b
    Examples:
      # Start on the default port (4321)
      nova serve --experimental

      # Start with the 3D topology view enabled
      nova serve --experimental --topology

      # Bind to a custom port
      nova serve --experimental --port 8080

      # Start without opening a browser (it opens one by default)
      nova serve --experimental --no-browser

      # Get another link for the running server (a link works once)
      nova serve --new-link

      # A link for someone who may only look
      nova serve --new-link --scope read

      # Sign every browser out, without restarting
      nova serve --end-sessions
    """
    require_directory(capsule_dir, "--capsule-dir")
    require_local_path(db_path, "--db-path")
    if (host_problem := bind_host_problem(host)) is not None:
        console.print(f"[red]error:[/red] {safe(host_problem)}", soft_wrap=True)
        raise typer.Exit(code=2)
    if scope is not None and not new_link:
        console.print("[red]error:[/red] --scope applies to --new-link only.", soft_wrap=True)
        raise typer.Exit(code=2)
    if end_sessions:
        if new_link:
            console.print(
                "[red]error:[/red] give --end-sessions or --new-link, not both.", soft_wrap=True
            )
            raise typer.Exit(code=2)
        _end_sessions()
        return
    if new_link:
        _print_new_link(
            host,
            port,
            https=bool(tls_cert or os.environ.get("NOVA_TLS_CERT_PATH")),
            topology=topology or tv5,
            scope=scope.value if scope else None,
        )
        return

    # Gate: --experimental is mandatory until graduation per ADR-0027.
    if not experimental:
        console.print(Panel(
            _EXPERIMENTAL_BANNER.format(reach=_reach(host)) + "\n\n"
            "[bold]To start the dashboard:[/bold] "
            "`nova serve --experimental`",
            title="nova serve",
            border_style="yellow",
        ))
        raise typer.Exit(code=0)

    # Bind safety — checked before any import so this security gate is always
    # reachable even when the [serve] extra is not installed.
    if non_loopback_bind_refused(host, insecure=insecure):
        console.print(Panel(
            f"[bold red]Refusing to bind to {safe(host)} without --insecure.[/bold red]\n\n"
            "The dashboard authenticates with a token but is designed for "
            "single-machine use. If you really need a non-localhost bind, pass "
            "[bold]--insecure[/bold] and put it behind your own TLS terminator.",
            border_style="red",
        ))
        raise typer.Exit(code=2)

    from novafabric.serve.allowed_hosts import AllowedHostError, resolve_allowed_hosts

    try:
        allowed_hosts = sorted(resolve_allowed_hosts(allowed_host))
    except AllowedHostError as exc:
        console.print(f"[red]error:[/red] {safe(exc)}", soft_wrap=True)
        raise typer.Exit(code=2) from None

    # Before a token is minted: an unusable registry fails every page of a started server.
    require_sqlite_database(db_path)

    # Lazy import: FastAPI/uvicorn live in the [serve] extra. If they aren't
    # installed, give a clear instruction rather than a stack trace.
    try:
        import uvicorn  # noqa: F401
        from fastapi import FastAPI  # noqa: F401
    except ImportError:
        console.print(Panel(
            "[bold red]The `serve` extra is not installed.[/bold red]\n\n"
            "Install it with:\n\n"
            f"  [bold]{rich_install_command('serve')}[/bold]\n\n"
            "(adds the local web server and the DuckDB and PyArrow libraries it uses).",
            title="nova serve",
            border_style="red",
        ))
        raise typer.Exit(code=1)

    # Resolve directories
    requested = (capsule_dir or default_capsule_dir()).absolute()
    resolved_capsule_dir = requested.resolve()
    if (problem := unlistable_directory_problem(resolved_capsule_dir)) is not None:
        console.print(
            f"[red]error:[/red] the capsule directory {safe(resolved_capsule_dir)} "
            f"cannot be listed ({safe(problem)}).",
            soft_wrap=True,
        )
        raise typer.Exit(code=2)
    if not resolved_capsule_dir.exists():
        # Not fatal — user might want to browse the registry alone.
        if capsule_dir is None and not os.environ.get("NOVAFABRIC_CAPSULE_DIR"):
            # Nobody named a directory: this is a home without a first capture.
            console.print("No runs yet: `nova capture <command>` records the first one.")
        else:
            console.print(
                f"[yellow]warning:[/yellow] capsule directory does not exist: "
                f"{safe(resolved_capsule_dir)} — `/api/runs` will return an empty list."
            )

    # ADR-0229 D2: refuse multi-tenant mode while any read-path store cannot
    # answer a tenant-scoped question. Checked here, before the token is minted
    # or a socket is bound, because the failure this prevents is silent —
    # serving one tenant's evidence to another — and a server that has already
    # started is one an operator will assume is correct.
    from novafabric.serve.tenancy import (
        MultiTenancyUnavailableError,
        assert_multi_tenant_ready,
    )

    try:
        assert_multi_tenant_ready()
    except MultiTenancyUnavailableError as exc:
        console.print(Panel(
            safe(exc),
            title="multi-tenant mode is not available",
            border_style="red",
        ))
        raise typer.Exit(code=2) from exc

    # ADR-0241 slice 1: first-party TLS, fail-closed on unusable material —
    # checked before a token is minted or a URL printed (review cli-b-19).
    from novafabric.server.config import TlsConfig, TlsConfigError, check_tls_config

    cert = str(tls_cert) if tls_cert else os.environ.get("NOVA_TLS_CERT_PATH")
    key = str(tls_key) if tls_key else os.environ.get("NOVA_TLS_KEY_PATH")
    tls = TlsConfig(enabled=bool(cert or key), cert_path=cert, key_path=key)
    try:
        check_tls_config(tls)
    except TlsConfigError as exc:
        console.print(f"[bold red]TLS configuration error:[/bold red] {safe(exc)}")
        raise typer.Exit(code=2) from None
    # Before a token is written and before the panel says "Listening".
    if address_in_use(host, port):
        _print_port_in_use(host, port)
        raise typer.Exit(code=EXIT_PORT_IN_USE)
    # The scheme the listener speaks, and an IPv6 literal in brackets.
    base_url = f"{'https' if tls.enabled else 'http'}://{_url_host(host)}:{port}"

    # Token + auth
    from novafabric.registry.store import get_db_path as _registry_db_path
    from novafabric.serve.app import create_app
    from novafabric.serve.auth import generate_token, write_token_file
    from novafabric.serve.browser_session import BrowserSessions
    from novafabric.serve.link_files import LINK_TICKET_TTL_S, link_dir

    token = generate_token()
    token_path = write_token_file(token)
    # What an export killed with the last server left: a copy of capsule content.
    from novafabric._paths import evidence_dir  # noqa: PLC0415
    from novafabric.evidence.workspace import sweep_exports  # noqa: PLC0415

    sweep_exports(evidence_dir())
    # The links below carry a single-use ticket from here, never the token.
    sessions = BrowserSessions(token, link_dir=link_dir())

    # Static dashboard (optional — ships in the wheel; absent during dev). Since
    # ADR-0299 it holds the dashboard only: `/` forwards to /dashboard/ and the
    # public pages (concepts, install, spec, showcase, docs) live on novafabric.ai.
    static_dir = Path(__file__).parent.parent / "serve" / "static"
    static_arg = static_dir if static_dir.exists() else None

    # The TV-5 router goes INTO create_app (extra_routers), so it is registered
    # before both the WebSocket catch-all and the "/" StaticFiles mount. Included
    # after create_app returned, /api/tv5/ws was shadowed by the catch-all.
    tv5_router: Any = None
    tv5_layout_pipe: Any = None
    if topology or tv5:
        try:
            tv5_router, tv5_layout_pipe = _build_tv5_router(token)
        except Exception as _e:  # noqa: BLE001
            console.print(f"[yellow]warning:[/yellow] TV-5 router failed to mount: {safe(_e)}")

    # Build the app WITHOUT the static mount (mounted last, below).
    from novafabric.kg.worker_memory import KGWorkerMemoryConfigError  # noqa: PLC0415
    from novafabric.serve.capsule_watcher import WatcherConfigError  # noqa: PLC0415

    try:
        app = create_app(
            token=token,
            capsule_dir=resolved_capsule_dir,
            hold_store=requested,
            # Resolve here so every router sees the file the panel prints; a bare None
            # makes the runs-index routes report "index does not exist yet" forever.
            db_path=db_path or _registry_db_path(),
            static_dir=None,          # mounted last — see below
            static_mounted_by_caller=static_arg is not None,
            # The CSP hashes the inline scripts of the site mounted below (issue #278).
            csp_static_dir=static_arg,
            topology_enabled=topology,
            topology_louvain_resolution=topology_louvain_resolution,
            extra_routers=[tv5_router] if tv5_router is not None else [],
            max_diff_calls=max_diff_calls,
            max_diff_bytes=max_diff_bytes,
            max_diff_concurrency=max_diff_concurrency,
            loopback_bind=host in LOOPBACK_HOSTS,
            max_diff_values=max_diff_values,
            max_diff_depth=max_diff_depth,
            max_diff_manifest_bytes=max_diff_manifest_bytes,
            allowed_hosts=allowed_hosts,
            browser_sessions=sessions,
            console_read_enabled=console_read,
        )
    except (WatcherConfigError, KGWorkerMemoryConfigError) as exc:
        # A typo in NOVA_WATCHER_BACKEND/_INTERVAL used to become `auto`
        # silently (audit L27); refuse before binding the port instead.
        console.print(f"[red]error:[/red] {safe(exc)}")
        raise typer.Exit(code=2) from None
    if tv5_layout_pipe is not None:
        app.state.tv5_layout_pipe = tv5_layout_pipe  # exposed to seed endpoint

    # Mount static files LAST — the "/" catch-all must not shadow any route above.
    if static_arg is not None and static_arg.exists():
        from novafabric.serve.static_assets import DashboardStaticFiles  # noqa: PLC0415

        app.mount(
            "/",
            DashboardStaticFiles(directory=str(static_arg)),
            name="site",
        )

    # Every URL printed here must be openable in a browser. `/topology/clusters`
    # and `/api/tv5/live` are DATA endpoints (Arrow stream / JSON) — printing
    # them as "Topology" made a working feature look broken, because following
    # the link renders binary. Point at the pages; keep the data URLs out.
    # A link ticket is a credential until it is used or expires, so like the token
    # it is printed only to a terminal a human is watching. Under nohup, systemd,
    # Docker/Kubernetes and CI, stdout is a durable, collected log, so a
    # non-interactive start prints the bare URLs, a non-reversible fingerprint and
    # the token file instead (as `nova server start` does).
    interactive = _stdout_is_terminal()

    def _link(page: str) -> str:
        """*page* with its own single-use ticket, or bare when nothing may be shown."""
        if not interactive:
            return f"{base_url}{page}"
        return f"{base_url}{page}?ticket={sessions.mint_link_ticket()}"

    printed_url = _link("/dashboard")
    # /api/docs and /api/openapi.json are public pages that read no token from their
    # URL, so the docs link carries none.
    api_docs = f"{base_url}/api/docs"
    topo_line = f"[bold]Topology:[/bold]  {safe(_link('/topology/'))}\n" if topology else ""
    tv5_line = f"[bold]TV-5 3D:[/bold]   {safe(_link('/topology/') + '#tv5')}\n" if tv5 else ""
    if interactive:
        token_note = (
            f"\n[dim]Each link works once, within {int(LINK_TICKET_TTL_S // 60)} minutes. "
            "For another, run:[/dim]\n"
            f"    {_new_link_command(port)}\n"
            f"[dim]or open {escape(base_url)}/dashboard and paste the token from "
            f"{safe(token_path)} (mode 0600).[/dim]\n"
        )
    else:
        from novafabric.serve.auth import token_fingerprint

        token_note = (
            f"\n[bold]Token:[/bold]     fingerprint {token_fingerprint(token)}, not shown "
            "because stdout is not a terminal.\n"
            f"[dim]Run `{_new_link_command(port)}` for a link, or read "
            "the token from "
            f"{safe(token_path)} (mode 0600), open "
            f"{escape(base_url)}/dashboard and paste it there.[/dim]\n"
        )
    console.print(Panel(
        _EXPERIMENTAL_BANNER.format(reach=_reach(host)) + "\n"
        f"[bold]Listening:[/bold] {escape(base_url)}\n"
        + (
            f"[bold]Also answers:[/bold] {safe(', '.join(allowed_hosts))}\n"
            if allowed_hosts
            else ""
        )
        + f"[bold]Capsules:[/bold]  {safe(resolved_capsule_dir)}\n"
        f"[bold]Registry:[/bold]  {safe(db_path or _registry_db_path())}\n\n"
        + f"[bold]Dashboard:[/bold] {safe(printed_url)}\n"
        f"[bold]API docs:[/bold]  {safe(api_docs)}\n"
        + topo_line
        + tv5_line
        + token_note
        + "[dim]Press Ctrl+C to stop.[/dim]",
        title="nova serve",
        border_style="green",
    ))

    if not no_browser and static_arg is not None:
        # Its own ticket: the printed one stays usable.
        url = f"{base_url}/dashboard?ticket={sessions.mint_link_ticket()}"
        # Open the browser after a short delay so the server has time to bind.
        def _open() -> None:
            time.sleep(0.6)
            try:
                webbrowser.open(url)
            except Exception:  # nosec B110 — non-fatal
                pass
        threading.Thread(target=_open, daemon=True).start()

    import uvicorn

    # Defence in depth (issue #278): the access log is off below, but should these
    # loggers ever record a request line, a `?token=` or `?ticket=` value is written
    # redacted.
    from novafabric.serve.log_redaction import install_token_redaction

    install_token_redaction()

    # X-Forwarded-* is believed only from the proxies listed here. uvicorn's own
    # default trusts 127.0.0.1, which every local process can connect from.
    trusted_proxies = os.environ.get("FORWARDED_ALLOW_IPS", "").strip()
    # A client that stops reading would otherwise hold its response for good.
    from novafabric.serve.send_deadline import send_deadline_protocol, send_timeout_seconds

    send_timeout = send_timeout_seconds()
    try:
        uvicorn.run(
            app,
            host=host,
            port=port,
            http=send_deadline_protocol(send_timeout) if send_timeout else "auto",
            log_level="warning",
            access_log=False,
            proxy_headers=bool(trusted_proxies),
            forwarded_allow_ips=trusted_proxies,
            # The length of a compressed answer can give away a secret in it.
            ws_per_message_deflate=False,
            ssl_certfile=cert if tls.enabled else None,
            ssl_keyfile=key if tls.enabled else None,
        )
    except KeyboardInterrupt:
        pass
    except SystemExit:
        # uvicorn logs the bind error and exits; it does not say what to do about it.
        if address_in_use(host, port):  # taken since the check above
            console.print()
            _print_port_in_use(host, port)
        raise
    finally:
        # Token file intentionally NOT cleared here: generate_token() reuses it on
        # the next start so process restarts (e.g. docker restart) keep the same
        # token. (Cookie sessions opened from a link live in memory and end here.)
        console.print("\n[dim]nova serve stopped.[/dim]")


def _new_link_command(port: int) -> str:
    """With ``--port N`` when the server is not on the port ``--new-link`` looks at."""
    return nova_command(
        "nova serve",
        options=["--new-link", None if port == DEFAULT_PORT else ("--port", str(port))],
    )


def _print_port_in_use(host: str, port: int) -> None:
    console.print(
        f"[red]error:[/red] port {safe(port)} on {safe(host)} is already in use. If that "
        f"is your dashboard, run `{safe(_new_link_command(port))}` for "
        "a link to it; otherwise choose another port with --port.",
        soft_wrap=True,
    )


def _used_link_dir() -> Path:
    """The link directory of this ``NOVAFABRIC_HOME``; exit 1 if no server has used it."""
    from novafabric.serve.link_files import link_dir

    directory = link_dir()
    if not (directory.parent / ".serve-token").is_file():
        console.print(
            f"[red]error:[/red] no nova serve has used {safe(directory.parent)}. "
            "Set NOVAFABRIC_HOME to the server's.",
            soft_wrap=True,
        )
        raise typer.Exit(code=1)
    return directory


def _end_sessions() -> None:
    """Tell the server of this ``NOVAFABRIC_HOME`` to drop every session and link."""
    from novafabric.serve.link_files import end_all_sessions

    directory = _used_link_dir()
    try:
        revoked = end_all_sessions(directory)
    except OSError as exc:
        console.print(f"[red]error:[/red] could not end the sessions: {safe(exc)}", soft_wrap=True)
        raise typer.Exit(code=1) from None
    _record_end_sessions(directory, revoked)
    console.print(
        f"Ended every dashboard session and unused link of {safe(directory.parent)} "
        f"and revoked {safe(revoked)} dashboard-link and topology-viewer token(s). "
        "Other tokens stay valid; revoke one to end its access.",
        soft_wrap=True,
    )


def _record_end_sessions(directory: Path, revoked: int) -> None:
    """Write the audit record of ``--end-sessions``.

    The sessions have ended by now, so nothing here may make the command look
    failed: a record that cannot be written is said, and the exit status stays 0.
    """
    from novafabric.serve import audit
    from novafabric.serve.auth import read_stored_token, token_fingerprint

    try:
        server_token = read_stored_token(directory.parent / ".serve-token")
        audit.append(
            action="session.end_all",
            args={"revoked_tokens": revoked},
            cli_equivalent=nova_command("nova serve", options=["--end-sessions"]),
            actor_token_fp=token_fingerprint(server_token),
        )
    except Exception as exc:  # noqa: BLE001
        # The type only: the message of an error may quote a value.
        console.print(
            "[yellow]warning:[/yellow] the audit record of this was not written "
            f"({safe(type(exc).__name__)})",
            soft_wrap=True,
        )


def _record_new_link(directory: Path) -> None:
    """Write the audit record of a link with admin rights; a scoped one has ``issue_token``.

    As for ``--end-sessions``, a record that cannot be written is said and the command goes on.
    """
    from novafabric.serve import audit
    from novafabric.serve.auth import read_stored_token, token_fingerprint

    try:
        server_token = read_stored_token(directory.parent / ".serve-token")
        audit.append(
            action="session.new_link",
            args={},
            cli_equivalent=nova_command("nova serve", options=["--new-link"]),
            actor_token_fp=token_fingerprint(server_token),
        )
    except Exception as exc:  # noqa: BLE001
        # The type only: the message of an error may quote a value.
        console.print(
            "[yellow]warning:[/yellow] the audit record of this link was not written "
            f"({safe(type(exc).__name__)})",
            soft_wrap=True,
        )


def _issued_link(directory: Path, scope: str) -> tuple[str, str]:
    """A scoped ticket, and the fingerprint of the token issued for it (audited)."""
    from novafabric.serve import audit, token_store
    from novafabric.serve.auth import read_stored_token, token_fingerprint
    from novafabric.serve.link_files import SCOPED_LINK_LABEL, create_scoped_link, scoped_token

    server_token = read_stored_token(directory.parent / ".serve-token")
    ticket = create_scoped_link(directory, server_token, scope)
    fingerprint = token_store.fingerprint(scoped_token(server_token, ticket))
    audit.append(
        action="issue_token",
        args={"label": SCOPED_LINK_LABEL, "scope": scope},
        cli_equivalent=nova_command("nova serve", options=["--new-link", ("--scope", scope)]),
        actor_token_fp=token_fingerprint(server_token),
        extra={"fingerprint": fingerprint},
    )
    return ticket, fingerprint


def _print_new_link(
    host: str, port: int, *, https: bool, topology: bool, scope: str | None = None
) -> None:
    """Print a new link for the server on *host*:*port*, sending it nothing.

    Printed also when stdout is not a terminal: the link was asked for, works
    once and expires, and `docker exec` without a terminal must get it.
    """
    from novafabric.serve.link_files import LINK_TICKET_TTL_S, create_link

    base_url = f"{'https' if https else 'http'}://{_url_host(host)}:{port}"
    directory = _used_link_dir()
    try:
        with socket.create_connection(("127.0.0.1" if host == "0.0.0.0" else host, port), 2):
            pass
    except OSError:
        console.print(
            f"[red]error:[/red] no server is listening on {escape(base_url)}. "
            "Start it with `nova serve --experimental`, or give its --port.",
            soft_wrap=True,
        )
        raise typer.Exit(code=1) from None
    pages = [("Dashboard", "/dashboard")] + ([("Topology", "/topology/")] if topology else [])
    try:
        for label, page in pages:
            if scope is None:
                ticket = create_link(directory)
                _record_new_link(directory)
                typer.echo(f"{label}: {base_url}{page}?ticket={ticket}")
                continue
            ticket, fingerprint = _issued_link(directory, scope)
            typer.echo(f"{label}: {base_url}{page}?ticket={ticket}")
            typer.echo(f"  {scope} scope, token fingerprint {fingerprint} (revoke it to end this)")
    except OSError as exc:
        console.print(f"[red]error:[/red] cannot write a link: {safe(exc)}", soft_wrap=True)
        raise typer.Exit(code=1) from None
    typer.echo(f"Each link works once, within {int(LINK_TICKET_TTL_S // 60)} minutes.")


def _stdout_is_terminal() -> bool:
    """True when stdout is a terminal. ``rich``'s ``is_terminal`` is not used: it
    reports True under ``FORCE_COLOR``, which CI systems set while logging stdout."""
    try:
        return sys.stdout.isatty()
    except (AttributeError, ValueError):  # replaced or closed stream
        return False


def _build_tv5_router(token: str) -> tuple[Any, Any]:
    """Build the TV-5 3D topology router (``/api/tv5/*``) and its layout pipeline.

    The TV-5 WebSocket (``/api/tv5/ws``) checks the Host header, the Origin and,
    with the app's :class:`~novafabric.serve.stream_auth.StreamAuth`, a token or
    ticket that holds ``read`` or more, inline before ``accept()``: the app-level
    authorization dependency stands aside for WebSockets (ADR-0228 OQ-2). Pass the
    router to ``create_app(extra_routers=...)`` so the WebSocket catch-all cannot
    shadow it.
    """
    import logging as _logging

    from novafabric.serve.topology.layout_pipeline_3d import LayoutPipeline3D
    from novafabric.serve.topology.router_tv5 import make_tv5_router
    from novafabric.serve.topology.snapshot_store_3d import SnapshotStore3D

    snap_store = SnapshotStore3D()
    layout_pipe = LayoutPipeline3D(snap_store)
    router = make_tv5_router(snap_store, layout_pipe, token=token)
    _logging.getLogger(__name__).info("TV-5 3D topology router mounted at /api/tv5/")
    return router, layout_pipe
