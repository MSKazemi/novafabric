"""Postgres DSNs that never show or pass on their password.

Three needs, one module (review storage-backup-09/-10):

* :func:`redact_dsn` — what a DSN may look like on a console or in a log:
  ``host/dbname``, never a user, a password, or the raw string. Four copies of
  this had drifted apart; one printed a keyword DSN's ``password=`` verbatim and
  another cut a URL password at its first ``@``, leaking the tail.
* :func:`libpq_args` — a DSN for a libpq client binary (``pg_dump``,
  ``pg_restore``) with the password moved out of it into ``PGPASSWORD``. Process
  argv is world-readable (``/proc/<pid>/cmdline``, ``ps -ef``) for the life of the
  process; the environment is not.
* :func:`connect_bounds` — how long a command a person runs waits for a database that
  does not answer.

Both URL DSNs (``postgresql://user:pass@host:5432/db?…``, including an unescaped
``@`` in the password and a ``password=`` query parameter) and libpq keyword DSNs
(``host=… password='…'``) are handled. A URL is split the way libpq splits it, not with
``urlsplit``: libpq looks for the ``@`` first, so ``#`` and ``?`` may stand in a password.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import unquote

_PASSWORD_ENV = "PGPASSWORD"

#: Seconds a command waits for one address to accept a connection. psycopg's default is
#: 130. Long enough for a serverless database that has to resume first.
_CONNECT_TIMEOUT_S = 30

#: A DSN that sets its own wait, or names a service file that may set it.
_OWN_WAIT = re.compile(r"(?:^|[?&\s])(?:connect_timeout|service)\s*=", re.IGNORECASE)

#: What libpq takes for a URL; it reads anything else as ``key=value`` pairs.
_LIBPQ_URL = re.compile(r"postgres(?:ql)?://")

#: A URL of any scheme (SQLAlchemy writes ``postgresql+psycopg://``). A keyword DSN never
#: matches, also when a value in it holds ``://``.
_ANY_URL = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://")

#: Every libpq key is written like this. ``PASSWORD`` is not one, so libpq refuses it, but
#: only after the DSN has been on a command line.
_KEY = re.compile(r"[a-z][a-z0-9_]*")

#: The keys whose value is a secret: those libpq marks as such, and the keys of SCRAM.
_SECRET_KEYS = frozenset({
    "password", "sslpassword", "oauth_client_secret", "scram_client_key", "scram_server_key",
})

#: The keys whose value may hold an unescaped ``@``. In another place it is more likely
#: the end of a password that holds a ``/`` or ``?``.
_KEYS_WITH_AT = _SECRET_KEYS | {
    "user", "application_name", "fallback_application_name", "options", "host", "passfile",
    "sslcert", "sslcrl", "sslcrldir", "sslkey", "sslkeylogfile", "sslrootcert",
}

#: A host or database name that is a whole DSN, or the user info of one. libpq takes it
#: for the name as it is, password included.
_DSN_AS_NAME = re.compile(r"://|:.*@", re.DOTALL)

#: A secret inside the value of another key, as in ``port=5432;password=…``: libpq takes
#: all of it for the value, and its errors repeat it. Only a secret counts: a database may
#: be called ``region=eu``.
_SECRET_IN_VALUE = re.compile(
    r"(?:passw(?:or)?d|pwd|oauth_client_secret|scram_(?:client|server)_key)\s*=",
    re.IGNORECASE,
)

#: The same for a value that may hold any text, or server settings such as
#: ``-c app.password=…``: here the secret has to follow a separator.
_SECRET_AFTER_SEPARATOR = re.compile(r"[;&,\s]" + _SECRET_IN_VALUE.pattern, re.IGNORECASE)

#: The keys whose value has a fixed form: a number, a word or a list of them, an address.
_FIXED_FORM_KEYS = frozenset({
    "channel_binding", "client_encoding", "connect_timeout", "gssdelegation", "gssencmode",
    "gsslib", "hostaddr", "keepalives", "keepalives_count", "keepalives_idle",
    "keepalives_interval", "load_balance_hosts", "max_protocol_version",
    "min_protocol_version", "port", "replication", "require_auth", "ssl_max_protocol_version",
    "ssl_min_protocol_version", "sslcertmode", "sslcompression", "sslmode", "sslnegotiation",
    "sslsni", "target_session_attrs", "tcp_user_timeout",
})

#: Never in such a value: the start of another pair, whatever its key is called.
_PAIR_MARK = re.compile("[;&=]")

#: The same in a host or a user, which may hold a lone ``;`` or ``=``.
_PAIR_IN_NAME = re.compile(r";\s*[\w.-]+\s*=")

#: What may stand before ``://`` in a log: a scheme the NATS client accepts, alone or
#: after the words of an error message. Anything else may be a password.
_BROKER_SCHEME = re.compile(r"(?:[^@,]*\s)?(?:nats|tls|wss?)", re.IGNORECASE)


def redact_dsn(dsn: str) -> str:
    """Reduce a DSN to ``host/dbname`` — never credentials, never the raw string.

    Anything unparseable degrades to ``"unknown"`` parts rather than ever echoing
    the input.
    """
    host = dbname = ""
    try:
        if _ANY_URL.match(dsn):
            url = _split_url(dsn, _ANY_URL)
            # libpq accepts these in a password, but a "?" or "#" there may also stand
            # for a query, and then the host is somewhere else.
            if not any(mark in (url.password or "") for mark in "?#"):
                host, dbname = _host_name(url.hosts), url.path[1:].partition("#")[0]
        else:
            pairs = dict(pair for pair in _parse_keywords(dsn) if pair[1])
            host, dbname = pairs.get("host", ""), pairs.get("dbname", "")
    except ValueError:
        pass
    return f"{host or 'unknown'}/{dbname or 'unknown'}"


def connect_bounds(dsn: str) -> dict[str, Any]:
    """``psycopg.connect`` arguments that bound the wait of a command for *dsn*.

    Empty when the operator already chose: in the DSN, in ``PGCONNECT_TIMEOUT`` or
    through a service, whose file may hold it. An established connection is not affected.
    """
    if os.environ.get("PGCONNECT_TIMEOUT") or os.environ.get("PGSERVICE"):
        return {}
    if _OWN_WAIT.search(unquote(dsn)):
        return {}
    return {"connect_timeout": _CONNECT_TIMEOUT_S}


def libpq_args(dsn: str) -> tuple[str, dict[str, str]]:
    """``(dsn_without_password, env)`` for a libpq client binary.

    *env* is ``{"PGPASSWORD": password}`` when the DSN carried one, else empty;
    merge it into the child's environment. A DSN without a password is returned
    unchanged. The other secrets (:data:`_SECRET_KEYS`, for example the passphrase of a
    client key) stay in the DSN: libpq has no environment variable for them.

    Raises:
        ValueError: a DSN that libpq cannot read, or a URL whose password may be in
            another place than it seems. The message never contains the DSN.
    """
    if _LIBPQ_URL.match(dsn):
        return _url_args(_split_url(dsn, _LIBPQ_URL), dsn)
    pairs = _parse_keywords(dsn)
    passwords = [value for key, value in pairs if key == "password"]
    if not passwords:
        return dsn, {}
    clean = " ".join(f"{key}={_quote(value)}" for key, value in pairs if key != "password")
    return clean, {_PASSWORD_ENV: passwords[-1]}  # libpq: the last one wins


def dsn_passwords(dsn: str) -> list[str] | None:
    """Every spelling of each secret in *dsn*, or ``None`` when they cannot be located.

    That includes a URL whose password holds an unescaped ``@``. libpq ends the password
    at the first one, so the text of its errors names the rest as the host.
    """
    try:
        if not _LIBPQ_URL.match(dsn):
            return [value for key, value in _parse_keywords(dsn) if key in _SECRET_KEYS and value]
        url = _split_url(dsn, _LIBPQ_URL)
    except ValueError:
        return None
    if "@" in (url.user or "") + (url.password or ""):
        return None
    raw = [url.password or "", *(value for key, value in url.params if key in _SECRET_KEYS)]
    return [spelling for value in raw if value for spelling in {value, unquote(value)}]


@dataclass(frozen=True)
class _Url:
    """The parts of a URL DSN, still percent-encoded."""

    scheme: str
    user: str | None
    password: str | None
    hosts: str
    path: str
    params: list[tuple[str, str]]


def _split_url(dsn: str, scheme: re.Pattern[str]) -> _Url:
    """Split a URL DSN as libpq does, except that the last ``@`` ends the user info.

    Raises:
        ValueError: libpq cannot read it, or a part of the password may stand after the
            user info. The message never contains the DSN.
    """
    match = scheme.match(dsn)
    if match is None:
        raise ValueError("malformed DSN: not a postgresql:// URL")
    rest = dsn[match.end():]
    user: str | None = None
    password: str | None = None
    first = re.search("[@/]", rest)
    if first is not None and first[0] == "@":
        end = re.compile("[/?]").search(rest, first.end())
        at = rest.rindex("@", 0, end.start() if end else len(rest))
        user, colon, secret = rest[:at].partition(":")
        password = secret if colon else None
        rest = rest[at + 1 :]
        if "?" in user:
            raise _misplaced("@")
        _check_value("user", unquote(user))
    before, mark, query = rest.partition("?")
    hosts, slash, path = before.partition("/")
    _check_hosts(hosts)
    if "@" in path:
        raise _misplaced("@")
    _check_value("dbname", unquote(path))
    params = []
    for item in query.split("&") if mark else []:
        key, equals, value = item.partition("=")
        key = unquote(key)
        if not item:
            continue
        if not equals or not _KEY.fullmatch(key):
            raise ValueError("malformed DSN: expected key=value, in lower case, after the '?'")
        if "@" in value and key not in _KEYS_WITH_AT:
            raise _misplaced("@")
        _check_value(key, unquote(value))
        params.append((key, value))
    return _Url(match[0], user, password, hosts, slash + path, params)


def _misplaced(mark: str) -> ValueError:
    return ValueError(
        f"malformed DSN: unexpected {mark!r}; percent-encode special characters in its parts"
    )


_SEPARATE = "separate key=value pairs with spaces, or with '&' after the '?' of a URL"


def _check_value(key: str, value: str) -> None:
    """Refuse a value that may hold the password of the DSN."""
    if key in ("host", "dbname") and _DSN_AS_NAME.search(value):
        raise ValueError(f"malformed DSN: the value of {key} is a DSN, not a name")
    # One port for each host; libpq takes the default for an empty one.
    if key == "port" and re.search("[^0-9]", "".join(p.strip() for p in value.split(","))):
        raise ValueError(f"malformed DSN: a port is not a number; {_SEPARATE}")
    if (key in _FIXED_FORM_KEYS and _PAIR_MARK.search(value)) or (
        key in ("host", "user") and _PAIR_IN_NAME.search(value)
    ):
        raise ValueError(f"malformed DSN: the value of {key} holds another pair; {_SEPARATE}")
    if key == "password":  # any text, and it never reaches the arguments
        return
    free_text = key == "options" or key in _SECRET_KEYS
    if (_SECRET_AFTER_SEPARATOR if free_text else _SECRET_IN_VALUE).search(value):
        raise ValueError(
            f"malformed DSN: a password is inside the value of another key; {_SEPARATE}"
        )


def _check_hosts(hosts: str) -> None:
    """Refuse what cannot be a host list: it may hold a password."""
    for item in hosts.split(","):
        name, _, port = item.partition(":")
        if item.startswith("["):
            name, bracket, port = item.partition("]")
            if not bracket or (port and not port.startswith(":")):
                raise _misplaced("[")
            port = port[1:]
        if port and not (port.isascii() and port.isdigit()):
            raise ValueError("malformed DSN: a port is not a number, or the host is missing")
        # An "@" in front is the name of an abstract socket.
        if "@" in unquote(name)[1:]:
            raise _misplaced("@")
        _check_value("host", unquote(name))


def _host_name(hosts: str) -> str:
    """The first host of a list, without its port."""
    if hosts.startswith("["):
        return hosts[1:].partition("]")[0]
    return re.split("[:,]", hosts, maxsplit=1)[0]


def _url_args(url: _Url, dsn: str) -> tuple[str, dict[str, str]]:
    in_query = [value for key, value in url.params if key == "password"]
    if url.password is None and not in_query:
        return dsn, {}
    # libpq: the query wins, and a "+" in it is a plus.
    password = unquote(in_query[-1] if in_query else url.password or "")
    user = f"{url.user.replace('@', '%40')}@" if url.user else ""
    # Without user info in front, libpq would end it at an "@" in the query.
    query = "&".join(
        f"{key}={value.replace('@', '%40')}" for key, value in url.params if key != "password"
    )
    clean = f"{url.scheme}{user}{url.hosts}{url.path}{'?' if query else ''}{query}"
    return clean, {_PASSWORD_ENV: password}


def _parse_keywords(dsn: str) -> list[tuple[str, str]]:
    """libpq ``key = value`` pairs; a value is bare or single-quoted (``\\'``, ``\\\\``)."""
    pairs: list[tuple[str, str]] = []
    i, n = 0, len(dsn)
    while True:
        while i < n and dsn[i].isspace():
            i += 1
        if i >= n:
            return pairs
        start = i
        while i < n and dsn[i] != "=" and not dsn[i].isspace():
            i += 1
        key = dsn[start:i]
        while i < n and dsn[i].isspace():
            i += 1
        if i >= n or dsn[i] != "=" or not key:
            raise ValueError("malformed keyword DSN: expected key=value")
        if not _KEY.fullmatch(key):
            raise ValueError("malformed keyword DSN: a key is not a lower-case word")
        i += 1
        while i < n and dsn[i].isspace():
            i += 1
        value: list[str] = []
        if i < n and dsn[i] == "'":
            i += 1
            while True:
                if i >= n:
                    raise ValueError("malformed keyword DSN: unterminated quoted value")
                ch = dsn[i]
                if ch == "\\" and i + 1 < n:
                    value.append(dsn[i + 1])
                    i += 2
                elif ch == "'":
                    i += 1
                    break
                else:
                    value.append(ch)
                    i += 1
        else:
            while i < n and not dsn[i].isspace():
                if dsn[i] == "\\" and i + 1 < n:
                    value.append(dsn[i + 1])
                    i += 2
                else:
                    value.append(dsn[i])
                    i += 1
        _check_value(key, "".join(value))
        pairs.append((key, "".join(value)))


def _quote(value: str) -> str:
    """A libpq keyword value, quoted when it needs to be."""
    if value and not any(c.isspace() or c in "'\\" for c in value):
        return value
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


_SCHEME_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789+.-")
#: What ends a user name, or shows that there is none.
_USER_END = re.compile(r"[/@:\s]")
#: What follows ``host:`` in a web URL that has no user info.
_PORT = re.compile(r"""[0-9]{1,5}(?=[/?#\s:,'")]|\Z)""")
_WEB_SCHEMES = ("http", "https", "ws", "wss")


def url_credential_spans(text: str, *, cut: bool = False) -> list[tuple[int, int]]:
    """Where the password, or lone web token, of each URL in *text* is.

    For a record that must not keep one. It also reads ``scheme:/``, what a path makes
    of a URL. A password may hold anything, a quote, a space or a newline, so it is
    taken to run to the last ``@`` of *text*: too much rather than too little. *cut* says
    that *text* was cut off, so a password whose ``@`` is gone runs to the end.

    One pass, with no search that starts over: the time grows with the length of *text*.
    """
    spans: list[tuple[int, int]] = []
    last_at = text.rfind("@")
    if last_at < 0 and not cut:
        return spans
    done = 0
    pos = 0
    while (at := text.find(":/", pos)) >= 0:
        pos = at + 2
        if at < 2 or text[at - 1] not in _SCHEME_CHARS or text[at - 2] not in _SCHEME_CHARS:
            continue  # ``C:/`` is a drive, not a scheme
        start = at + 2 + text.startswith("/", at + 2)
        if start < done or text.startswith(("/", "["), start):
            continue
        end = _USER_END.search(text, start)
        if end is None:
            continue
        web = text[max(0, at - 5) : at].lower().endswith(_WEB_SCHEMES)
        if end[0] == "@":
            further = _USER_END.search(text, end.end())  # ``user@domain:password@``
            if further is not None and further[0] == ":" and last_at > further.start():
                end = further
            elif web:  # a user name alone, over http(s), is often a token
                slash = text.find("/", start)
                secret_end = text.rfind("@", start, slash if slash >= 0 else len(text))
                spans.append((start, secret_end))
                done = secret_end
                continue
        if end[0] != ":" or (web and _PORT.match(text, end.end())):
            continue
        secret = end.end()
        secret_end = last_at if last_at >= secret else (len(text) if cut else secret)
        if secret_end > secret:
            spans.append((secret, secret_end))
            done = secret_end
    return spans


_PASSWORD_KEY = re.compile(r"(?i)(?<![A-Za-z0-9])(?:password|passwd|pwd)[ \t]*=[ \t]*")


def password_keyword_spans(text: str, *, cut: bool = False) -> list[tuple[int, int]]:
    """Where each ``password=…;`` value of *text* is, spaces and newlines included.

    As in an ODBC connection string. A quoted or braced value is left to the line rules,
    which know where it ends. *cut* says that *text* was cut off, so a value without
    its ``;`` runs to the end.
    """
    spans: list[tuple[int, int]] = []
    done = 0
    semicolon = -1
    for found in _PASSWORD_KEY.finditer(text):
        start = found.end()
        if start < done or text.startswith(("'", '"', "{", "["), start):
            continue
        if semicolon < start:
            semicolon = text.find(";", start)
            if semicolon < 0:
                semicolon = len(text)
        if semicolon == len(text) and not cut:
            break
        if semicolon > start:
            spans.append((start, semicolon))
            done = semicolon
    return spans


def redact_url_credentials(url: str | None) -> str:
    """A broker URL (or comma-separated list) without its credentials, for a log.

    Everything between the scheme and the last ``@`` is replaced, so a password
    holding ``@`` or ``,`` cannot leak its tail; of a list with credentials only
    the part after the last ``@`` survives. A URL without ``@`` is unchanged.
    The scheme is shown only if it is one: of ``user:pass@a,nats://user:pass@b``
    the text before ``://`` holds a password.
    """
    if url is None:
        return "None"
    head, at, tail = url.rpartition("@")
    if not at:
        return url
    scheme, sep, _ = head.partition("://")
    shown = scheme + sep if sep and _BROKER_SCHEME.fullmatch(scheme) else ""
    return f"{shown}***@{tail}"
