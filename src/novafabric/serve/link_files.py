"""Link tickets made by ``nova serve --new-link`` for a server that is already running.

The command sends nothing to the server. It leaves the digest of a random ticket, as an
empty file, in a directory only its user can write, beside the token file; the server
takes it from there, once. Whoever can write there can already read the token, and no
secret goes to whatever happens to listen on the port.
"""

from __future__ import annotations

import hashlib
import os
import secrets
import stat
import time
from pathlib import Path
from typing import Final

from novafabric._paths import serve_token_path

#: How long a dashboard link works, whether the server printed it or the command did.
LINK_TICKET_TTL_S: Final = 600.0


def link_dir() -> Path:
    """Where the command and the server of one ``NOVAFABRIC_HOME`` meet."""
    return serve_token_path().parent / "serve-links"


def _entry(directory: Path, ticket: str) -> Path:
    return directory / hashlib.sha256(ticket.encode("utf-8", "surrogatepass")).hexdigest()


def _only_mine_to_write(directory: Path) -> bool:
    """False when another user owns *directory* or may write to it (POSIX only)."""
    if not hasattr(os, "geteuid"):
        return True
    try:
        info = os.stat(directory)
    except OSError:
        return False
    return info.st_uid == os.geteuid() and not info.st_mode & (stat.S_IWGRP | stat.S_IWOTH)


def create_link(directory: Path) -> str:
    """A new ticket; expired ones are removed first.

    Raises:
        OSError: the directory cannot be made private or written.
    """
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    directory.chmod(0o700)  # mkdir's mode is masked, and ignored for one that exists
    for old in directory.iterdir():
        if time.time() - old.lstat().st_mtime > LINK_TICKET_TTL_S:
            old.unlink(missing_ok=True)
    ticket = secrets.token_urlsafe(32)
    os.close(os.open(_entry(directory, ticket), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    return ticket


def take_link(directory: Path, ticket: str) -> bool:
    """Use *ticket* up. True if this user made it and it has not expired.

    Nothing is taken from a directory that another user owns or can write to.
    """
    if not _only_mine_to_write(directory):
        return False
    path = _entry(directory, ticket)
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
