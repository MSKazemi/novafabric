"""Local bearer-token auth for the server when OIDC is disabled (ADR-0184).

Secure-by-default local mode: instead of granting anonymous admin, the server
requires an auto-generated bearer token. Token resolution has parity with
``novafabric.serve.auth`` (the dashboard's session token):

1. ``NOVAFABRIC_SERVER_TOKEN`` env var — pin a stable token in Docker / CI.
2. Existing ``$NOVAFABRIC_HOME/.server-token`` file — survive restarts.
3. Fresh cryptographically-random token (persisted mode ``0600``).
"""

from __future__ import annotations

import hashlib
import logging
import secrets
from pathlib import Path
from typing import Final

from novafabric._paths import server_token_path
from novafabric._safe_path import write_private_file
from novafabric._token_env import read_token_env

_log = logging.getLogger(__name__)

TOKEN_ENV: Final[str] = "NOVAFABRIC_SERVER_TOKEN"

#: Subject the local token authenticates as (always role ``admin``).
LOCAL_ADMIN_SUBJECT: Final[str] = "local-admin"

#: Characters of the hex digest used to identify a token without revealing it.
FINGERPRINT_LEN: Final[int] = 12


def token_fingerprint(token: str) -> str:
    """Return a short, non-reversible identifier for ``token``.

    Used where an operator needs to tell two tokens apart -- log lines,
    non-interactive start-up output -- without the secret itself appearing on a
    stream a supervisor may capture. This is a digest, deliberately *not* a
    prefix of the token: a prefix would disclose part of the secret.
    """
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    return digest[:FINGERPRINT_LEN]


def _stored_token(path: Path) -> str | None:
    """The token stored at *path*: ``None`` if absent, ``""`` if empty or unreadable.

    An unreadable or non-UTF-8 file is logged and treated as holding no token,
    never left to escape as a traceback at server start.
    """
    try:
        return path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as exc:
        _log.warning(
            "cannot read the local server token file %s (%s); using a fresh token",
            path,
            type(exc).__name__,
        )
        return ""


def generate_token() -> str:
    """Return the local server auth token.

    Priority (highest to lowest):
    1. NOVAFABRIC_SERVER_TOKEN env var — allows pinning a stable token.
    2. Existing .server-token file — survives process restarts.
    3. Fresh cryptographically-random token.
    """
    env_token = read_token_env(TOKEN_ENV)
    if env_token:
        return env_token
    stored = _stored_token(server_token_path())
    if stored:
        return stored
    return secrets.token_urlsafe(32)


def write_token_file(token: str) -> Path:
    """Write the token to ``$NOVAFABRIC_HOME/.server-token`` with mode 0600.

    Returns the path.
    """
    # 0600 from the first byte (write_text then chmod left it at the umask mode
    # meanwhile), durable, and never written through a link planted at the name.
    from novafabric.capsule._manifest_write import check_export_directory  # noqa: PLC0415

    check_export_directory(server_token_path().parent)
    return write_private_file(server_token_path(), (token + "\n").encode("utf-8"))


def _create_token_file(path: Path, token: str) -> str:
    """Create the absent token file holding *token*; return the token now on disk.

    Several server workers can start at once with no file. The file is created
    exclusively, so the first worker's token wins and every later worker adopts
    it instead of overwriting it with a token of its own (which would leave each
    worker accepting a different secret). A filesystem without hard links falls
    back to a plain atomic write.
    """
    from novafabric.capsule._manifest_write import check_export_directory  # noqa: PLC0415

    check_export_directory(path.parent)
    data = (token + "\n").encode("utf-8")
    try:
        write_private_file(path, data, exclusive=True)
    except FileExistsError:
        winner = _stored_token(path)
        if winner:
            return winner
        write_private_file(path, data)
    except OSError:
        write_private_file(path, data)
    return token


def ensure_local_token() -> tuple[str, Path]:
    """Resolve the local token and make sure the token file holds it (mode 0600).

    Returns ``(token, token_file_path)``. The file is created if absent, and
    rewritten if it is empty, so an operator on the same machine can always
    recover the token the server accepts without restarting the server. A file
    that exists but cannot be read is left untouched.
    """
    path = server_token_path()
    env_token = read_token_env(TOKEN_ENV)
    if env_token:
        if not path.exists():
            write_token_file(env_token)
        return env_token, path
    stored = _stored_token(path)
    if stored:
        return stored, path
    token = secrets.token_urlsafe(32)
    if stored is None:
        return _create_token_file(path, token), path
    if path.is_file() and _is_blank(path):
        write_token_file(token)
    return token, path


def _is_blank(path: Path) -> bool:
    """True when *path* is readable and holds only whitespace."""
    try:
        return not path.read_bytes().strip()
    except OSError:
        return False
