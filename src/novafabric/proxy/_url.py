"""An upstream URL as it may be shown, logged or recorded."""
from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from urllib.parse import unquote, urlsplit, urlunsplit

#: True while this thread or task sends a request whose URL is not to be logged.
_UNLOGGED: ContextVar[bool] = ContextVar("novafabric_unlogged_request", default=False)


def _is_loggable(_record: logging.LogRecord) -> bool:
    return not _UNLOGGED.get()


# httpx logs every request's full URL, userinfo and query included, at INFO.
logging.getLogger("httpx").addFilter(_is_loggable)


@contextmanager
def request_not_logged() -> Iterator[None]:
    """Keep the HTTP client's own log line out, for a URL that may hold a secret."""
    token = _UNLOGGED.set(True)
    try:
        yield
    finally:
        _UNLOGGED.reset(token)


def split_userinfo(url: str) -> tuple[str, tuple[str, str] | None]:
    """``(url without userinfo, (user, password) or None)``, percent-decoded."""
    parts = urlsplit(url)
    userinfo, at, hostport = parts.netloc.rpartition("@")
    if not at:
        return url, None
    user, _, password = userinfo.partition(":")
    bare = urlunsplit(parts._replace(netloc=hostport))
    return bare, ((unquote(user), unquote(password)) if user or password else None)


_NOT_SHOWN = "<invalid URL, not shown>"


def redacted_url(url: str) -> str:
    """*url* without userinfo, query or fragment, any of which may carry a secret.

    A URL that does not parse as an http(s) one is not shown at all: with no scheme,
    or a password holding ``/``, ``?`` or ``#``, the secret is not where userinfo is
    stripped from. An ``@`` after the host is the trace such a password leaves, and an
    encoded one in the host that of user info whose separators are encoded too.
    """
    try:
        parts = urlsplit(url)
        _ = parts.port  # raises on a port that is not a number
    except ValueError:
        return _NOT_SHOWN
    if (
        parts.scheme not in ("http", "https")
        or not parts.hostname
        or "@" in parts.path + parts.query + parts.fragment
    ):
        return _NOT_SHOWN
    netloc = parts.netloc.rpartition("@")[2]
    if "@" in unquote(netloc):
        return _NOT_SHOWN
    return urlunsplit((parts.scheme, netloc, parts.path, "", ""))


def upstream_url_error(url: str) -> str | None:
    """Why a proxy cannot use *url*, quoting no part of it that may be secret."""
    if not url.startswith(("http://", "https://")):
        return f"must start with http:// or https://, got {redacted_url(url)!r}"
    try:
        parts = urlsplit(url)
        _ = parts.port
    except ValueError:
        pass
    else:
        if parts.hostname and "@" not in parts.fragment:
            return None
    # An unencoded password: the HTTP client's own errors would quote a piece of it.
    return (
        "has a host or port that does not parse (percent-encode a password that "
        "holds '#', '/', '?' or '['); URL not shown"
    )


def failure_text(exc: BaseException) -> str:
    """*exc* as text to answer, record and log for a forwarded request that failed.

    An error raised while the request is being written quotes what it refused,
    which can be a client's header value (``Illegal header value b'...'``), so its
    own words are left out.
    """
    import httpx

    if isinstance(exc, (httpx.LocalProtocolError, UnicodeError)):
        return f"the request could not be sent; check its headers ({type(exc).__name__})"
    return str(exc) or type(exc).__name__


def error_without_url(exc: Exception, url: str) -> str:
    """The text of a failed request to *url*, holding no part of it that may be secret."""
    import httpx

    from novafabric.events.hygiene import scrub_url

    # The peer chooses a reply's bytes and ``Location``, which these quote and which
    # may echo the request. A URL with no scheme has its user name quoted as one, and
    # an invalid URL has a piece of its password quoted.
    if isinstance(
        exc,
        (httpx.ProtocolError, httpx.ProxyError, httpx.UnsupportedProtocol, httpx.InvalidURL,
         UnicodeError),
    ):
        return type(exc).__name__
    return scrub_url(str(exc), url)
