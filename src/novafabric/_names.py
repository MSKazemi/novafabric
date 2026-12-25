"""What a new name of a user, group, organization, workspace, role or API key may hold.

Two accounts whose names differ only by something that is not seen look the same in every
list, so a role can be given to, or taken from, the wrong one. Only new names are checked:
a stored one can always be read, changed and removed.
"""

from __future__ import annotations

import unicodedata

from novafabric._oneline import _BLANK_LOOKING

#: The bidi embeddings, overrides and isolates, which reorder the text around them, the
#: zero-width space and the byte order mark. The joiners U+200C and U+200D are not here:
#: Persian, several Indic scripts and emoji sequences are spelled with them.
_HIDDEN = frozenset(
    map(chr, (*range(0x202A, 0x202F), *range(0x2066, 0x206A), 0x200B, 0xFEFF))
)


def _shows(ch: str) -> bool:
    # Not a space, a control or format character, or a mark that needs a letter to sit on.
    return unicodedata.category(ch)[0] not in "ZCM" and not _BLANK_LOOKING.match(ch)


def name_problem(name: str) -> str | None:
    """Why *name* is refused as a new name, to follow the name of the field; else ``None``."""
    categories = {unicodedata.category(ch) for ch in name}
    if "Cs" in categories:  # a lone surrogate, which JSON can spell
        return "holds a character that cannot be written as UTF-8"
    if not any(map(_shows, name)):
        return "must not be blank"
    if "Cc" in categories or not _HIDDEN.isdisjoint(name):
        return (
            "must not hold a control character, a bidirectional control, a zero-width space "
            "or a byte order mark"
        )
    return None


def checked_name(name: str) -> str:
    """*name*, or a ``ValueError`` that says why it is refused (for a model validator)."""
    if problem := name_problem(name):
        raise ValueError(problem)
    return name
