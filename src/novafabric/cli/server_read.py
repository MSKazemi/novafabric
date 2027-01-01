"""CLI: read workspaces, service accounts and webhooks of a running ``nova server``.

Experimental. Each command is one ``GET`` on an existing route, always over HTTP,
so the server decides who may read and the commands add no access rule of their
own. Nothing here creates, changes, disables or retries anything.

  nova server workspace list|show
  nova server service-account list
  nova server webhook list|deliveries

Exit codes: 0 read; 1 the server refused, could not be reached or answered
something else than the expected JSON; 2 usage error.
"""

from __future__ import annotations

import json
import re
from typing import Annotated, Any, Optional
from urllib.parse import quote, urlsplit

import typer

from novafabric._oneline import one_line, printable
from novafabric.cli._markup import safe
from novafabric.proxy._url import redacted_url

_BINDING_LIMIT = (
    "A workspace-bound key is limited to its workspace only when the server sets "
    "server.api_keys.enforce_workspace_binding (off by default)."
)
#: A workspace or webhook id. Refusing anything else keeps an id from changing the route.
#: Webhook ids of earlier releases can start with - or _.
_ID_RE = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9._:-]{0,127}")


def _group(name: str, what: str) -> typer.Typer:
    return typer.Typer(
        name=name,
        help=f"Read {what} of a running server (experimental). {_BINDING_LIMIT}",
        no_args_is_help=True,
    )


workspace_app = _group("workspace", "workspaces and their memberships")
service_account_app = _group("service-account", "service accounts")
webhook_app = _group("webhook", "webhook subscriptions and their deliveries")

_ServerOption = Annotated[str, typer.Option("--server", help="Server URL (http:// or https://).")]
_TokenOption = Annotated[
    Optional[str],  # noqa: UP007
    typer.Option(
        "--token",
        help="Bearer token or API key (default: NOVA_ADMIN_TOKEN, then `nova login`).",
    ),
]
_JsonOption = Annotated[bool, typer.Option("--json", help="Print the server's answer as JSON.")]


def _usage_error(message: str) -> typer.Exit:
    typer.echo(f"Error: {message}", err=True)
    return typer.Exit(code=2)


def _failed(message: str) -> typer.Exit:
    typer.echo(message, err=True)
    return typer.Exit(code=1)


def _segment(value: str, name: str) -> str:
    if not _ID_RE.fullmatch(value):
        raise _usage_error(
            f"{name} is 1-128 characters from A-Z a-z 0-9 . _ : - and does not start with . or :"
        )
    return quote(value, safe="")


def _warn_if_unencrypted(server_url: str) -> None:
    """Say on stderr that a token leaves this machine over plain HTTP."""
    if not server_url.lower().startswith("http://"):
        return
    from novafabric.replay._child_observer import is_loopback_host

    try:
        host = urlsplit(server_url).hostname
    except ValueError:
        return  # not a URL: the request refuses it
    if host and not is_loopback_host(host):
        typer.echo(
            f"Warning: the token is sent unencrypted over HTTP to {one_line(host, 200)}. "
            "Use an https:// URL.",
            err=True,
        )


def _get(
    path: str, *, server: str, token: str | None, params: dict[str, Any] | None = None
) -> dict[str, Any]:
    """The JSON object *server* answers to ``GET path``; exit 1 or 2 otherwise."""
    import httpx

    from novafabric.cli.server import _admin_token

    server_url = server.rstrip("/")
    if not server_url.startswith(("http://", "https://")):
        raise _usage_error("--server must be an http:// or https:// URL.")
    shown = redacted_url(server_url)  # it may hold a password

    bearer: str | None = _admin_token(token)
    if not bearer:
        try:
            from novafabric.cli.login import get_token

            bearer = get_token(server_url)
        except Exception:  # noqa: BLE001 — no stored credential is not an error
            bearer = None
    headers = {"Authorization": f"Bearer {bearer}"} if bearer else {}
    if bearer:
        _warn_if_unencrypted(server_url)

    try:
        resp = httpx.get(server_url + path, headers=headers, params=params or None, timeout=15)
    except (httpx.InvalidURL, UnicodeError):
        # Its text can quote a part of a password in the URL.
        raise _usage_error("--server is not a valid URL.") from None
    except httpx.HTTPError as exc:
        raise _failed(f"Could not reach {shown}: {one_line(exc, 500)}") from None

    if resp.status_code != 200:
        hint = {
            401: " Send a token (--token, NOVA_ADMIN_TOKEN, or nova login).",
            403: " The token's role or workspace does not allow this read.",
        }.get(resp.status_code, "")
        raise _failed(
            f"Server refused: HTTP {resp.status_code}: {one_line(resp.text, 500)}{hint}"
        )
    try:
        data = resp.json()
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise _unexpected(shown)
    return data


def _unexpected(shown: str) -> typer.Exit:
    return _failed(
        f"{shown} answered HTTP 200 with something else than the expected JSON. "
        "Check that --server names a nova server."
    )


def _rows(data: dict[str, Any], key: str, server: str) -> list[dict[str, Any]]:
    rows = data.get(key)
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise _unexpected(redacted_url(server))
    return rows


def _print_json(data: dict[str, Any]) -> None:
    typer.echo(json.dumps(data, indent=2))


def _cell(value: object) -> str:
    if value is None:
        return "—"
    if isinstance(value, list):
        value = ", ".join(str(item) for item in value)
    return safe(one_line(value, 200))


def _print_table(title: str, columns: tuple[str, ...], rows: list[dict[str, Any]]) -> None:
    from rich.console import Console
    from rich.table import Table

    table = Table(title=safe(title))
    for column in columns:
        table.add_column(column, no_wrap=column.endswith("id"))
    for row in rows:
        table.add_row(*(_cell(row.get(column)) for column in columns))
    # Wide, non-terminal console so long values are not truncated in pipes.
    Console(emoji=False, width=200).print(table)


def _say_truncated(truncated: object, what: str) -> None:
    if truncated:
        typer.echo(f"The server holds more {what} than it returned: these are not all of them.")


def _listing(
    data: dict[str, Any],
    key: str,
    *,
    server: str,
    as_json: bool,
    what: str,
    columns: tuple[str, ...],
) -> None:
    rows = _rows(data, key, server)
    if as_json:
        _print_json(data)
        return
    if rows:
        _print_table(what.capitalize(), columns, rows)
    else:
        typer.echo(f"No {what}.")
    _say_truncated(data.get("truncated"), what)


@workspace_app.command("list")
def workspace_list_cmd(
    server: _ServerOption,
    org: Annotated[
        Optional[str],  # noqa: UP007
        typer.Option("--org", help="Only workspaces of this organization id."),
    ] = None,
    token: _TokenOption = None,
    as_json: _JsonOption = False,
) -> None:
    """List the workspaces of a server (needs the admin role). Experimental.

    A workspace-bound key is refused when the server enforces bindings.

    Scope: one server.

    \b
    Examples:
      nova server workspace list --server https://nova.example.com
      nova server workspace list --server https://nova.example.com --json
    """
    data = _get(
        "/v0/workspaces",
        server=server,
        token=token,
        params={"org_id": org} if org is not None else None,
    )
    _listing(
        data,
        "workspaces",
        server=server,
        as_json=as_json,
        what="workspaces",
        columns=("id", "org_id", "slug", "name", "created_at", "created_by"),
    )


@workspace_app.command("show")
def workspace_show_cmd(
    workspace_id: Annotated[str, typer.Argument(help="Workspace id (see `workspace list`).")],
    server: _ServerOption,
    token: _TokenOption = None,
    as_json: _JsonOption = False,
) -> None:
    """Show one workspace and its memberships (needs the admin role). Experimental.

    The memberships are those of this workspace only: global role assignments are
    not memberships, so this is not the full list of who can act in it.

    Scope: one server.

    \b
    Examples:
      nova server workspace show <ws-id> --server https://nova.example.com
    """
    data = _get(
        f"/v0/workspaces/{_segment(workspace_id, 'WORKSPACE_ID')}", server=server, token=token
    )
    workspace = data.get("workspace")
    if not isinstance(workspace, dict):
        raise _unexpected(redacted_url(server))
    members = _rows(data, "memberships", server)
    if as_json:
        _print_json(data)
        return
    for field in ("id", "org_id", "slug", "name", "created_at", "created_by"):
        typer.echo(printable(f"{field}: {one_line(workspace.get(field, '—'), 200)}"))
    if members:
        _print_table("Memberships", ("principal", "role", "created_at", "created_by"), members)
    else:
        typer.echo("No memberships.")
    _say_truncated(data.get("memberships_truncated"), "memberships")


@service_account_app.command("list")
def service_account_list_cmd(
    server: _ServerOption,
    token: _TokenOption = None,
    as_json: _JsonOption = False,
) -> None:
    """List the service accounts of a server (needs the admin role). Experimental.

    No token is shown: the server keeps none. A workspace-bound key is refused
    when the server enforces bindings.

    Scope: one server.

    \b
    Examples:
      nova server service-account list --server https://nova.example.com
    """
    data = _get("/v0/service-accounts", server=server, token=token)
    _listing(
        data,
        "service_accounts",
        server=server,
        as_json=as_json,
        what="service accounts",
        columns=("id", "name", "description", "disabled", "created_at", "created_by"),
    )


@webhook_app.command("list")
def webhook_list_cmd(
    server: _ServerOption,
    token: _TokenOption = None,
    as_json: _JsonOption = False,
) -> None:
    """List webhook subscriptions (needs the auditor or admin role). Experimental.

    Targets are shown as the server masks them.

    Scope: one server.

    \b
    Examples:
      nova server webhook list --server https://nova.example.com
    """
    data = _get("/v0/webhooks", server=server, token=token)
    _listing(
        data,
        "webhooks",
        server=server,
        as_json=as_json,
        what="webhooks",
        columns=("hook_id", "url", "event_types", "workspace", "disabled", "updated_at"),
    )


@webhook_app.command("deliveries")
def webhook_deliveries_cmd(
    hook_id: Annotated[
        str,
        typer.Argument(
            help="Webhook id (see `webhook list`). An id that starts with - goes last, after --."
        ),
    ],
    server: _ServerOption,
    status: Annotated[
        Optional[str],  # noqa: UP007
        typer.Option("--status", help="Only deliveries in this state."),
    ] = None,
    limit: Annotated[int, typer.Option("--limit", min=1, max=500, help="Rows per page.")] = 50,
    cursor: Annotated[
        Optional[str],  # noqa: UP007
        typer.Option("--cursor", help="Page cursor from a previous call."),
    ] = None,
    token: _TokenOption = None,
    as_json: _JsonOption = False,
) -> None:
    """List delivery attempts of one webhook, newest first (auditor or admin). Experimental.

    The table leaves the payload out; --json includes it as the server sends it.
    The server's delivery log is bounded and pruned.

    Scope: one server.

    \b
    Examples:
      nova server webhook deliveries <hook-id> --server https://nova.example.com
      nova server webhook deliveries <hook-id> --server https://nova.example.com --status failed
    """
    params: dict[str, Any] = {"limit": limit}
    if status is not None:
        params["status"] = status
    if cursor is not None:
        params["cursor"] = cursor
    data = _get(
        f"/v0/webhooks/{_segment(hook_id, 'HOOK_ID')}/deliveries",
        server=server,
        token=token,
        params=params,
    )
    rows = _rows(data, "deliveries", server)
    if as_json:
        _print_json(data)
        return
    if rows:
        _print_table(
            f"Deliveries ({one_line(data.get('total', len(rows)))} in all)",
            (
                "delivery_id",
                "event_type",
                "status",
                "attempts",
                "last_status_code",
                "last_error",
                "created_at",
                "next_attempt_at",
            ),
            rows,
        )
    else:
        typer.echo("No deliveries.")
    next_cursor = data.get("next_cursor")
    if next_cursor:
        typer.echo(f"Next page: add --cursor {one_line(next_cursor, 200)}")
