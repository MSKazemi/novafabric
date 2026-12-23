"""CLI commands: ``nova login`` and ``nova logout``.

ADR-0018 names the Device Authorization Grant (RFC 8628) against the IdP as the
target. **What exists today is only the server's DEMO grant** (M5): ``nova login``
posts to ``/v0/auth/device/code``, mounted only with
``NOVAFABRIC_SERVER_DEMO_DEVICE_GRANT`` (off by default), whose HS256 tokens the
real verifier never accepts. It does not contact an identity provider. A real
deployment authenticates with an IdP-issued bearer token, an API key, or an
offline token (``nova server issue-token``).

Credentials are stored in ``~/.config/novafabric/credentials.json`` (mode 0600).
The file is a JSON object keyed by server URL:

    {
        "http://localhost:7433": {
            "access_token": "...",
            "refresh_token": "...",
            "expiry": "2026-06-01T12:00:00+00:00",
            "server_url": "http://localhost:7433"
        }
    }

Local-mode CLI commands (``nova capture``, ``nova validate``, …) never require
credentials — auth is only for server-mode operations.
"""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Optional

import typer

from novafabric._safe_path import write_private_file

#: A test or caller sets either to move the credentials; ``None`` means "ask when needed".
_CRED_DIR: Path | None = None
_CRED_FILE: Path | None = None


def _cred_file() -> Path:
    """The stored-credentials file, resolved when asked (``~/.config/novafabric``)."""
    if _CRED_FILE is not None:
        return _CRED_FILE
    from novafabric._paths import user_config_dir

    return (_CRED_DIR if _CRED_DIR is not None else user_config_dir()) / "credentials.json"

_DEVICE_CODE_PATH = "/v0/auth/device/code"

#: How to authenticate against a real server — shared by every message that
#: tells the user ``nova login`` cannot (M5).
_REAL_AUTH_HINT = (
    "For a real server, obtain an access token from your identity provider and send "
    "it as 'Authorization: Bearer <token>', or use an API key or an offline token "
    "('nova server issue-token')."
)


# ---------------------------------------------------------------------------
# Credential helpers
# ---------------------------------------------------------------------------


class CredentialsUnreadableError(Exception):
    """The credentials file exists but cannot be read as a JSON object."""


def _load_credentials() -> dict[str, object]:
    """Return the stored credentials; ``{}`` only when no file exists.

    Raises:
        CredentialsUnreadableError: the file exists but is unreadable, not
            UTF-8, not JSON, or not a JSON object. It is never read as "no
            credentials": the file may still hold tokens.
    """
    if not _cred_file().exists():
        return {}
    try:
        data = json.loads(_cred_file().read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:  # ValueError: JSONDecodeError, UnicodeDecodeError
        raise CredentialsUnreadableError(f"{_cred_file()}: {exc}") from exc
    if not isinstance(data, dict):
        raise CredentialsUnreadableError(f"{_cred_file()}: not a JSON object")
    return data


def _save_credentials(creds: dict[str, object]) -> None:
    # Owner-only from the first byte, durable, never written through a link
    # (write_text then chmod left the tokens at the umask mode meanwhile).
    write_private_file(_cred_file(), json.dumps(creds, indent=2).encode("utf-8"))


def get_token(server_url: str) -> str | None:
    """Return a valid access token for *server_url*, or None if not logged in.

    Auto-refreshes if the token has expired and a refresh token is available.
    An unreadable credentials file counts as not logged in (no token is sent).
    """
    try:
        creds = _load_credentials()
    except CredentialsUnreadableError:
        return None
    entry = creds.get(server_url)
    if not entry or not isinstance(entry, dict):
        return None

    raw_at = entry.get("access_token")
    access_token: str | None = str(raw_at) if isinstance(raw_at, str) else None
    raw_exp = entry.get("expiry")
    expiry_str: str | None = str(raw_exp) if isinstance(raw_exp, str) else None

    if not access_token:
        return None

    # Check expiry
    if expiry_str and _expired(expiry_str):
        # Token expired — try refresh
        return _try_refresh(server_url, entry) or None

    return access_token


def _expired(expiry_str: str) -> bool:
    """Whether a stored expiry is over. Unreadable or without an offset counts as over."""
    try:
        expiry = datetime.fromisoformat(expiry_str)
    except ValueError:
        return True
    return expiry.tzinfo is None or expiry <= datetime.now(timezone.utc)


def _try_refresh(server_url: str, entry: dict[str, object]) -> str | None:
    """Attempt to refresh using refresh_token. Returns new access_token or None."""
    import httpx

    refresh_token = entry.get("refresh_token")
    if not refresh_token:
        return None

    try:
        resp = httpx.post(
            f"{server_url.rstrip('/')}/v0/auth/token",
            json={
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
            },
            timeout=15,
        )
        data = resp.json()
    except Exception:  # noqa: BLE001
        return None

    if "access_token" in data:
        try:
            creds = _load_credentials()
        except CredentialsUnreadableError:
            return None  # never replace a file we could not read
        creds[server_url] = _build_entry(server_url, data)
        _save_credentials(creds)
        return str(data["access_token"])
    return None


def _build_entry(server_url: str, token_response: dict[str, object]) -> dict[str, object]:
    raw_ei = token_response.get("expires_in", 3600)
    expires_in = int(raw_ei) if isinstance(raw_ei, (int, float, str)) else 3600
    expiry = datetime.fromtimestamp(
        time.time() + expires_in, tz=timezone.utc
    ).isoformat()
    return {
        "access_token": token_response.get("access_token"),
        "refresh_token": token_response.get("refresh_token"),
        "expiry": expiry,
        "server_url": server_url,
    }


# ---------------------------------------------------------------------------
# ``nova login``
# ---------------------------------------------------------------------------


def login_cmd(
    server: Annotated[
        str,
        typer.Option(
            "--server",
            help="URL of the NovaFabric server (e.g. http://localhost:7433).",
        ),
    ] = "http://localhost:7433",
) -> None:
    """Log in through a server's DEMO device grant (local testing only).

    Talks only to the server's demo RFC 8628 endpoints, which exist only when
    the server runs with NOVAFABRIC_SERVER_DEMO_DEVICE_GRANT=1 (off by
    default). It does not contact your identity provider, and the server's API
    does not accept the token it stores. Against a real server, use an
    IdP-issued bearer token, an API key, or `nova server issue-token`.

    Scope: single server.

    \b
    Examples:
      nova login --server https://nova.example.com
    """
    import httpx

    server_url = server.rstrip("/")

    # Check the store before the device flow: replacing a file we cannot read
    # would silently drop every other server's credentials in it.
    try:
        _load_credentials()
    except CredentialsUnreadableError as exc:
        typer.echo(
            f"Cannot read the credentials file ({exc}); nothing was changed. "
            "Fix or remove it, or run `nova logout` to clear all stored credentials.",
            err=True,
        )
        raise typer.Exit(code=1) from None

    typer.echo(f"Logging in to {server_url} …")

    # Step 1: request device code
    try:
        resp = httpx.post(
            f"{server_url}{_DEVICE_CODE_PATH}",
            json={"server_url": server_url},
            timeout=15,
        )
    except Exception as exc:  # noqa: BLE001
        typer.echo(f"Failed to contact server: {exc}", err=True)
        raise typer.Exit(code=1)
    if resp.status_code == 404:
        # M5: the production default. Say why, instead of a bare "404 Not Found".
        typer.echo(
            f"{server_url} does not expose the demo device grant ({_DEVICE_CODE_PATH}). "
            "`nova login` speaks only to that demo flow, which a server mounts only "
            "with NOVAFABRIC_SERVER_DEMO_DEVICE_GRANT=1 (off by default); it does not "
            f"contact your identity provider. {_REAL_AUTH_HINT}",
            err=True,
        )
        raise typer.Exit(code=1)
    try:
        resp.raise_for_status()
        data = resp.json()
    except Exception as exc:  # noqa: BLE001
        typer.echo(f"Failed to contact server: {exc}", err=True)
        raise typer.Exit(code=1)

    device_code: str = data["device_code"]
    user_code: str = data["user_code"]
    verification_uri: str = data["verification_uri"]
    interval: int = int(data.get("interval", 5))
    expires_in: int = int(data.get("expires_in", 300))

    typer.echo("")
    typer.echo("  To complete login, visit:")
    typer.echo(f"    {verification_uri}")
    typer.echo(f"  Enter code: {user_code}")
    typer.echo("")
    typer.echo("Waiting for approval …")

    # Step 2: poll until approved or expired
    deadline = time.monotonic() + expires_in
    while time.monotonic() < deadline:
        time.sleep(interval)
        try:
            poll_resp = httpx.post(
                f"{server_url}/v0/auth/token",
                json={"device_code": device_code},
                timeout=15,
            )
            poll_data = poll_resp.json()
        except Exception as exc:  # noqa: BLE001
            typer.echo(f"Poll error: {exc}", err=True)
            raise typer.Exit(code=1)

        error = poll_data.get("error")
        if error == "authorization_pending":
            continue
        if error == "expired_token":
            typer.echo("Device code expired. Run `nova login` again.", err=True)
            raise typer.Exit(code=1)
        if "access_token" in poll_data:
            break
        typer.echo(f"Unexpected response: {poll_data}", err=True)
        raise typer.Exit(code=1)
    else:
        typer.echo("Login timed out. Run `nova login` again.", err=True)
        raise typer.Exit(code=1)

    # Step 3: store credentials
    creds = _load_credentials()
    creds[server_url] = _build_entry(server_url, poll_data)
    _save_credentials(creds)

    typer.echo(f"Logged in to {server_url} as {poll_data.get('subject', 'unknown')}.")
    typer.echo(f"Credentials stored in {_cred_file()}")
    typer.echo(
        "warning: this is a demo device-grant token, not accepted by the server's API "
        f"verifier (requests with it get 401). {_REAL_AUTH_HINT}",
        err=True,
    )


# ---------------------------------------------------------------------------
# ``nova logout``
# ---------------------------------------------------------------------------


def logout_cmd(
    server: Annotated[
        Optional[str],  # noqa: UP007
        typer.Option(
            "--server",
            help="Server URL to log out of. Omit to log out of all servers.",
        ),
    ] = None,
) -> None:
    """Remove stored credentials for a NovaFabric server.

    An unreadable credentials file is never reported as "no credentials": with
    --server it exits 1 and leaves the file alone; without --server the file is
    replaced by an empty store, which removes everything in it.

    Scope: single server.

    \b
    Examples:
      nova logout --server https://nova.example.com
    """
    try:
        creds = _load_credentials()
    except CredentialsUnreadableError as exc:
        if server:
            typer.echo(
                f"Cannot read the credentials file ({exc}); nothing was removed. "
                "Run `nova logout` without --server to clear all stored credentials.",
                err=True,
            )
            raise typer.Exit(code=1) from None
        _save_credentials({})
        typer.echo(f"Cleared an unreadable credentials file: {_cred_file()}")
        typer.echo("Logged out of all servers.")
        return
    if not creds:
        typer.echo("No credentials stored.")
        return

    if server:
        server_url = server.rstrip("/")
        if server_url in creds:
            del creds[server_url]
            _save_credentials(creds)
            typer.echo(f"Logged out of {server_url}.")
        else:
            typer.echo(f"No credentials found for {server_url}.")
    else:
        for url in list(creds.keys()):
            del creds[url]
        _save_credentials(creds)
        typer.echo("Logged out of all servers.")
