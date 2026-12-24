"""Where a NovaSeal Merkle log lives: a SQLite path or a Postgres DSN.

A log location is a string. It is never passed through ``Path()`` before it is
known to be a path: ``Path("postgres://u:p@h/db")`` collapses ``//`` to ``/``,
and the result looks like a relative file path. Until audit H2 (2026-10-22) the
config loader then created that path as a directory tree in the current
directory — password included — and capture sealing opened a SQLite file there
instead of the configured Postgres log.

Accepted DSN schemes: ``postgres://``, ``postgresql://`` and the SQLAlchemy
spelling ``postgresql+psycopg://`` (rewritten to ``postgresql://``, the form
psycopg 3 connects with). Any other ``scheme://`` — ``postgresql+psycopg2://``
(a driver NovaFabric does not ship), ``mysql://``, … — and a DSN that already
lost a slash (``postgres:/…``) are refused, never opened as a file.

A DSN is shown to people only through :func:`redact_location`, which drops the
password; NovaSeal does not write an accepted DSN to disk.

``user:password@host[:port][/db]`` with no scheme is refused too
(:func:`refuse_address_without_scheme`): opened as a file it created one named
with the password. The shape is a value whose first path component holds a ``:``
and that has an ``@`` further on. It is also a legal file name, so:

- ``./name:x@y.db`` or an absolute path says it is a file, and is opened as one;
- an existing file of exactly that name is still opened read-only (verification,
  export, backup); ``MerkleLog`` writes nothing to it.

A message that names such a file uses :func:`shown_location`, which drops the
password.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from novafabric._percent_names import decode_parameter_names

__all__ = [
    "MerkleLocationError",
    "MerkleLogUnreachableError",
    "is_plain_path",
    "is_postgres_dsn",
    "normalize_location",
    "redact_location",
    "refuse_address_without_scheme",
    "shown_location",
]

_LIBPQ_SCHEMES = ("postgres://", "postgresql://")
_SQLALCHEMY_PSYCOPG = "postgresql+psycopg://"
_URL_LIKE = re.compile(r"^[A-Za-z][A-Za-z0-9+.\-]+:/")
# What may precede the user name: spaces or quotes pasted with the value, then a
# scheme and its slashes. A scheme counts only with a slash, so that
# "user:password@host" is not read as the scheme "user".
_BEFORE_USER = re.compile(r"^[\s\"']*(?:[A-Za-z][A-Za-z0-9+.\-]*:[/\\]+)?")
# ``?password=…`` in a URL and ``password=…`` in a keyword string.
_PASSWORD_ASSIGNMENT = re.compile(
    r"((?i:password|passwd|pwd)\s*=\s*)(?:'(?:\\.|[^'\\])*+'?|[^\s&\"']+)"
)
_PASSWORD_NAME = re.compile(r"(?i)password|passwd|pwd")
# What a plain file path does not hold: ``:/`` of a URL, "@", a password
# assignment. A false "not plain" only means a path is not repeated to the reader.
_MAY_HOLD_A_CREDENTIAL = re.compile(r":/|@|(?i:password|passwd|pwd)\s*=")
# A libpq keyword/value DSN ("host=db user=nova password=x"): a first token
# "key=" with no path separator before the "=".
_LIBPQ_KEYWORD = re.compile(r"^[A-Za-z_]+\s*=")
# A relative value whose first component is "name:…", with an "@" later: the shape of
# "user:password@host" written without a scheme.
_SCHEMELESS_USERINFO = re.compile(r"[^/:]*+:.*@", re.DOTALL)


class MerkleLocationError(ValueError):
    """A configured Merkle log location is neither a file path nor a usable DSN."""


class MerkleLogUnreachableError(RuntimeError):
    """The database that holds the Merkle log did not accept a connection.

    Deliberately not a ``MerkleError``: verification reads one of those as a finding
    against the log or the capsule, and an outage says nothing about either. The
    message holds no password.
    """


def is_postgres_dsn(location: str | Path | None) -> bool:
    """True for a Postgres DSN NovaSeal opens with psycopg (after normalisation)."""
    if location is None or isinstance(location, Path):
        return False
    return location.startswith((*_LIBPQ_SCHEMES, _SQLALCHEMY_PSYCOPG))


def is_plain_path(location: str) -> bool:
    """True when *location* cannot be carrying a credential, so it may be repeated."""
    return not _MAY_HOLD_A_CREDENTIAL.search(location)


def _redact_userinfo(text: str) -> str:
    """*text* with everything from the user name's ``:`` to the last ``@`` masked.

    The user name ends at the first ``:``, whatever it holds (``@``, ``/``), and
    the password at the LAST ``@`` of the whole string, so one holding ``@``,
    ``/``, ``?`` or ``#`` is masked whole (review trust-evidence-16). An address
    with a port and an ``@`` further on loses more than its password: too much,
    never too little.
    """
    head, at, tail = text.rpartition("@")
    before_user = _BEFORE_USER.match(head)
    colon = head.find(":", before_user.end() if before_user else 0)
    if not at or colon < 0:
        return text
    if _PASSWORD_ASSIGNMENT.search(head):
        tail = "***"  # the last "@" may be part of that password
    return f"{head[:colon]}:***@{tail}"


def redact_location(location: str | Path) -> str:
    """*location* safe to print: a password in it is replaced with ``***``.

    Works on malformed URLs too (``postgres:/user:pw@host`` has no netloc, so a
    URL parser would not find its password).
    """
    # Decoded first, so that both rules below see the name libpq would read.
    text = decode_parameter_names(str(location), _PASSWORD_NAME.search)
    return _PASSWORD_ASSIGNMENT.sub(r"\1***", _redact_userinfo(text))


def shown_location(location: str | Path) -> str:
    """*location*, a file, as a message may name it.

    A path is returned as it is, unless it has the shape of ``user:password@host``
    with no scheme: then it is masked like a DSN, because it may be one.
    """
    text = str(location)
    return redact_location(text) if _SCHEMELESS_USERINFO.match(text) else text


def refuse_address_without_scheme(location: str | Path) -> None:
    """Refuse *location* when it reads as ``user:password@host`` with no scheme.

    Raises:
        MerkleLocationError: it does; the message shows the password as ``***``.
    """
    text = str(location)
    if _SCHEMELESS_USERINFO.match(text):
        raise MerkleLocationError(
            f"merkle_db {redact_location(text)!r} looks like a database address without "
            "a scheme, so no file of that name is created or written: use "
            "postgresql://user:password@host/dbname, or prefix a file name with ./ "
            "(an existing file of that name can still be read)"
        )


def normalize_location(location: str | Path) -> str | Path:
    """Return a DSN as a libpq ``str``, a file location as an expanded ``Path``.

    Raises :class:`MerkleLocationError` (the message never carries a password)
    for an empty value, a non-Postgres or unsupported-driver URL, a libpq
    keyword/value string, a DSN that lost a ``/`` (``postgres:/…``), a value
    with ``://`` further in, such as a DSN wrapped in quotes, or a
    ``user:password@host`` with no scheme that names no existing file.
    """
    if isinstance(location, Path):
        return location.expanduser()
    text = location.strip()
    if not text:
        raise MerkleLocationError("merkle_db is empty")
    if text.startswith(_LIBPQ_SCHEMES):
        return text
    if text.startswith(_SQLALCHEMY_PSYCOPG):
        return "postgresql://" + text[len(_SQLALCHEMY_PSYCOPG) :]
    if _LIBPQ_KEYWORD.match(text):
        # psycopg accepts this form, but as a Path it became a SQLite file named
        # after the password, created in the current directory.
        raise MerkleLocationError(
            "merkle_db looks like a libpq keyword/value connection string, which is not "
            "supported (it would be opened as a file name): use "
            "postgresql://user:password@host/dbname, or prefix a file name that contains "
            "'=' with ./"
        )
    if _URL_LIKE.match(text):
        scheme = text.split(":", 1)[0]
        raise MerkleLocationError(
            f"merkle_db {redact_location(text)!r} is not a supported log location: "
            f"scheme {scheme!r} is not one of postgres://, postgresql://, "
            "postgresql+psycopg:// and it is not a file path"
        )
    if "://" in text:
        raise MerkleLocationError(
            "merkle_db holds '://' but does not start with postgres://, postgresql:// or "
            "postgresql+psycopg:// (check for quotes around it); it is not opened as a "
            "file and is not shown here"
        )
    path = Path(text).expanduser()
    if _SCHEMELESS_USERINFO.match(text):
        if not os.path.isfile(path):
            refuse_address_without_scheme(text)
        return path  # an existing file: it is read; MerkleLog refuses to write it
    if _SCHEMELESS_USERINFO.match(str(path)):
        # "./name:x@y": Path drops the "./" that says it is a file, and the string
        # form is read again (resolve_merkle_db_uri), so keep it explicit.
        return Path.cwd() / path
    return path
