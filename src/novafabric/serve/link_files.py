"""Link tickets made by ``nova serve --new-link`` for a server that is already running.

The command sends nothing to the server. It leaves the digest of a random ticket, as an
empty file, in a directory only its user can write, beside the token file; the server
takes it from there, once. Whoever can write there can already read the token, and no
secret goes to whatever happens to listen on the port.

A **scoped** link (``--scope read|operate``) stands for an issued token of that scope
instead of the server token. That token is derived from the server token and the ticket,
so only its digest is stored and the holder of the link cannot compute it; revoking it
ends the link's session. The entry has its own name, so that a server which knows only
default links takes nothing.

``nova serve --end-sessions`` changes the **end mark** beside the token file; the server
drops every session and unused link when it sees a new one.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import stat
import time
from pathlib import Path
from typing import Final

from novafabric._paths import serve_token_path
from novafabric._safe_path import write_private_file
from novafabric.serve import token_store

#: How long a dashboard link works, whether the server printed it or the command did.
LINK_TICKET_TTL_S: Final = 600.0
#: The scopes a link can be limited to.
LINK_SCOPES: Final = ("read", "operate")
#: The label of the issued token behind a scoped link.
SCOPED_LINK_LABEL: Final = "dashboard-link"
#: The label of the short-lived token minted for a topology viewer on another origin.
TOPOLOGY_VIEWER_LABEL: Final = "topology-viewer"
#: ``--end-sessions`` revokes by these, so no token issued on request may carry one.
RESERVED_LABELS: Final = (SCOPED_LINK_LABEL, TOPOLOGY_VIEWER_LABEL)

_SCOPED_SUFFIX: Final = ".scoped"
_SCOPED_DOMAIN: Final = b"novafabric/serve/scoped-link/v1\x00"
_END_MARK: Final = "serve-sessions-ended"


def link_dir() -> Path:
    """Where the command and the server of one ``NOVAFABRIC_HOME`` meet."""
    return serve_token_path().parent / "serve-links"


def _entry(directory: Path, ticket: str, *, scoped: bool = False) -> Path:
    name = hashlib.sha256(ticket.encode("utf-8", "surrogatepass")).hexdigest()
    return directory / (name + _SCOPED_SUFFIX if scoped else name)


def _only_mine_to_write(directory: Path) -> bool:
    """False when another user owns *directory* or may write to it (POSIX only)."""
    if not hasattr(os, "geteuid"):
        return True
    try:
        info = os.stat(directory)
    except OSError:
        return False
    return info.st_uid == os.geteuid() and not info.st_mode & (stat.S_IWGRP | stat.S_IWOTH)


def _prepare(directory: Path) -> None:
    """Make *directory* private and remove the expired entries in it."""
    from novafabric.capsule._manifest_write import check_export_directory  # noqa: PLC0415

    check_export_directory(directory)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    directory.chmod(0o700)  # mkdir's mode is masked, and ignored for one that exists
    for old in directory.iterdir():
        if time.time() - old.lstat().st_mtime > LINK_TICKET_TTL_S:
            old.unlink(missing_ok=True)


def _leave(entry: Path) -> None:
    os.close(os.open(entry, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))


def create_link(directory: Path) -> str:
    """A new ticket; expired ones are removed first.

    Raises:
        OSError: the directory cannot be made private or written.
    """
    _prepare(directory)
    ticket = secrets.token_urlsafe(32)
    _leave(_entry(directory, ticket))
    return ticket


def scoped_token(server_token: str, ticket: str) -> str:
    """The issued token a scoped link's session stands for."""
    return hmac.new(
        server_token.encode("utf-8"),
        _SCOPED_DOMAIN + ticket.encode("utf-8", "surrogatepass"),
        hashlib.sha256,
    ).hexdigest()


def create_scoped_link(directory: Path, server_token: str, scope: str) -> str:
    """A new ticket whose session holds *scope*, through a token issued for it.

    Raises:
        ValueError: *scope* is not one a link can be limited to.
        OSError: the directory or the token store cannot be written.
    """
    if scope not in LINK_SCOPES:
        raise ValueError(f"a link can be limited to {', '.join(LINK_SCOPES)}; not {scope!r}")
    _prepare(directory)
    ticket = secrets.token_urlsafe(32)
    token_store.issue(SCOPED_LINK_LABEL, scoped_token(server_token, ticket), scope)
    _leave(_entry(directory, ticket, scoped=True))
    return ticket


def take_link(directory: Path, ticket: str, *, scoped: bool = False) -> bool:
    """Use *ticket* up. True if this user made it, for this kind, and it has not expired.

    Nothing is taken from a directory that another user owns or can write to.
    """
    if not _only_mine_to_write(directory):
        return False
    path = _entry(directory, ticket, scoped=scoped)
    try:
        info = path.lstat()
        path.unlink()  # succeeds for one caller only
    except OSError:
        return False
    if not stat.S_ISREG(info.st_mode):
        return False
    if hasattr(os, "geteuid") and info.st_uid != os.geteuid():
        return False
    return time.time() - info.st_mtime <= LINK_TICKET_TTL_S


def end_mark_path(directory: Path) -> Path:
    """The end mark of the server that reads links from *directory*."""
    # Beside the directory, not in it: the entries in it expire.
    return directory.parent / _END_MARK


def read_end_mark(directory: Path) -> bytes | None:
    """The current end mark, ``b""`` if there never was one, ``None`` if unreadable."""
    try:
        return end_mark_path(directory).read_bytes()
    except FileNotFoundError:
        return b""
    except OSError:
        return None


def end_all_sessions(directory: Path) -> int:
    """End every session and unused link of the server that reads *directory*.

    Also revokes the tokens issued to back scoped links, which have no other use, and
    the ones minted for topology viewers on another origin.

    Returns:
        How many of those tokens were revoked.

    Raises:
        OSError: the mark or the token store cannot be written, or a pending link
            cannot be removed.
    """
    from novafabric.capsule._manifest_write import check_export_directory  # noqa: PLC0415

    check_export_directory(directory)
    write_private_file(end_mark_path(directory), secrets.token_urlsafe(16).encode("ascii"))
    if directory.is_dir():
        for entry in directory.iterdir():
            entry.unlink(missing_ok=True)
    return token_store.revoke_label(SCOPED_LINK_LABEL) + token_store.revoke_label(
        TOPOLOGY_VIEWER_LABEL
    )
