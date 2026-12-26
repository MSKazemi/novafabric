"""What a new name of a user, group, organization, workspace, role or API key may hold.

Two accounts whose names differ only by something that is not seen look the same in every
list, so a role can be given to, or taken from, the wrong one. Only new names are checked:
a stored one can always be read, changed and removed.
"""

from __future__ import annotations

import unicodedata

from novafabric._oneline import _BLANK_LOOKING, hidden_characters

#: Refused wherever it stands. :func:`hidden_characters` allows the zero-width space between
#: letters of a script written without spaces, where a name has no line to break.
_ZERO_WIDTH_SPACE = "\u200b"

#: Looked at before the characters: a request chooses the length, and routes check on the
#: event loop.
MAX_NAME_CHARS = 1024


def _shows(ch: str) -> bool:
    # Not a space, a control or format character, or a mark that needs a letter to sit on.
    return unicodedata.category(ch)[0] not in "ZCM" and not _BLANK_LOOKING.match(ch)


def name_problem(name: str) -> str | None:
    """Why *name* is refused as a new name, to follow the name of the field; else ``None``."""
    if len(name) > MAX_NAME_CHARS:
        return f"must be at most {MAX_NAME_CHARS:,} characters"
    # Each distinct character once where that answers: a request chooses the length.
    chars = set(name)
    categories = {unicodedata.category(ch) for ch in chars}
    if "Cs" in categories:  # a lone surrogate, which JSON can spell
        return "holds a character that cannot be written as UTF-8"
    if not any(map(_shows, chars)):
        return "must not be blank"
    if name in (".", ".."):  # a URL drops these segments, so a browser cannot remove them
        return 'must not be "." or ".."'
    if (
        categories & {"Cc", "Zl", "Zp"}
        or _ZERO_WIDTH_SPACE in name
        or any(ch != " " and unicodedata.category(ch) == "Zs" for ch in chars)
        or next(hidden_characters(name), None) is not None
    ):
        return (
            "must not hold a control character, an invisible character, a bidirectional "
            "control, a line or paragraph separator, or a space other than the ASCII one"
        )
    return None


def checked_name(name: str) -> str:
    """*name*, or a ``ValueError`` that says why it is refused (for a model validator)."""
    if problem := name_problem(name):
        raise ValueError(problem)
    return name
