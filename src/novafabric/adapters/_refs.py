"""A name a caller gives for a dataset, a model or a checkpoint, without its credentials."""
from __future__ import annotations

import re
from urllib.parse import SplitResult, urlsplit, urlunsplit

#: A query or fragment of ``name=value`` pairs, in a reference that is not a URL.
_PARAMETERS = re.compile(r"[?#][^?#]*=")
#: A ``:secret@`` still there after cleaning, whatever stands before it. A pinned
#: ``name:tag@sha256:...`` is the one form of it that is not a password.
_LEFT_PASSWORD = re.compile(r":[^/@]*@(?!sha(?:256|512):)")


def clean_ref(ref: str) -> str:
    """*ref* without the places a URL carries a credential: userinfo, query and fragment.

    A name with no scheme and no host keeps a ``?`` or ``#`` that is not followed by a
    ``name=value`` pair.

    Raises:
        ValueError: *ref* cannot be parsed, or what may be a password would be left in
            it (an odd user name, a URL inside a URL), so it cannot be kept.
    """
    cleaned = _cleaned(ref)
    if _LEFT_PASSWORD.search(cleaned):
        raise ValueError("what may be a password is left in the reference")
    return cleaned


def _cleaned(ref: str) -> str:
    parts = urlsplit(ref)
    if not (parts.scheme or parts.netloc):
        found = _PARAMETERS.search(ref)
        return ref[: found.start()] if found else ref
    if _split_password(parts):
        raise ValueError("a password that is not percent-encoded")
    host, path = parts.netloc.rpartition("@")[2], parts.path
    if not parts.netloc and not path.startswith("/"):
        # "user:password@host" without "//"; "name:tag@sha256:..." is a pinned name.
        first, slash, rest = path.partition("/")
        _, at, after = first.rpartition("@")
        if at and not after.startswith(("sha256:", "sha512:")):
            path = after + slash + rest
    if (host, path) == (parts.netloc, parts.path) and "?" not in ref and "#" not in ref:
        return ref
    return urlunsplit((parts.scheme, host, path, "", ""))


def _split_password(parts: SplitResult) -> bool:
    """A ``/``, ``?`` or ``#`` in a password ends the host early: ``user:pa/ss@host``."""
    if "@" in parts.netloc or "@" not in parts.path + parts.query + parts.fragment:
        return False
    try:
        port = parts.port  # raises when what follows the ":" is not a number
    except ValueError:
        return True
    # A password that starts with digits reads as a port: "user:12/rest@host".
    host = parts.hostname or ""
    return port is not None and "." not in host and ":" not in host and host != "localhost"
