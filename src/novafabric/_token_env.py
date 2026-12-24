"""Read a token from the environment, or refuse one that cannot be used.

A byte that is not UTF-8 reaches Python as a lone surrogate, which no file, digest
or HTTP header can hold: the command failed later with a traceback, after it had
written its other files. A refusal names the variable and never shows the value.
"""

from __future__ import annotations

import os

__all__ = ["UnusableTokenError", "check_header_token", "read_token_env"]


class UnusableTokenError(ValueError):
    """A token variable or option holds something that is not a usable token."""


def read_token_env(name: str, *, header: bool = False) -> str:
    """The token in the variable *name* without surrounding space; ``""`` if unset.

    With *header* the token is one this process sends, so it must also fit an HTTP
    header (:func:`check_header_token`).

    Raises:
        UnusableTokenError: the value is not UTF-8, or does not fit a header.
    """
    value = os.environ.get(name, "").strip()
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise UnusableTokenError(
            f"{name} is not valid UTF-8 text (the value is not shown); set it again"
        ) from None
    return check_header_token(value, name) if header else value


def check_header_token(value: str, source: str) -> str:
    """*value*, when it can be sent as ``Authorization: Bearer <value>``.

    The HTTP client's own error for such a header repeats the header, token included.

    Raises:
        UnusableTokenError: it holds a character outside printable ASCII.
    """
    if not (value.isascii() and value.isprintable()):
        raise UnusableTokenError(
            f"{source} holds a character an HTTP header cannot carry (the value is not "
            "shown); a token is printable ASCII on one line"
        )
    return value
