"""An upstream URL as it may be shown, logged or recorded."""
from __future__ import annotations

from urllib.parse import unquote, urlsplit, urlunsplit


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
    stripped from. An ``@`` after the host is the trace such a password leaves.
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
