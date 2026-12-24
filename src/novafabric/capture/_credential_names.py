"""Does a field, header or variable name say that its value is a credential?

For the guards that refuse a record or drop a variable by name. The names are those of
:mod:`novafabric.capture._url_params`; a guard keeps only the extra names of its own.
"""

from __future__ import annotations

import re
import unicodedata

from novafabric.capture._url_params import NESTED_CREDENTIAL_PARAMS

__all__ = ["STORED_CONTEXT", "credential_name_in", "is_stored_read"]

#: Validation-context key for a record read back from a capsule or file
#: (``model_validate(..., context={STORED_CONTEXT: True})``). A name the shared list
#: gained later is refused on a new record only: stored evidence must stay readable.
STORED_CONTEXT = "stored"

#: Ordinary words inside a longer name (``signature_algorithm``, ``sig_count``), so they
#: count only when they are the whole name.
_WHOLE_NAME_ONLY = frozenset({"sig", "signature"})

_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")
_CAMEL_BOUNDARY_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")

_BY_COMPACT_NAME = {_NON_ALNUM_RE.sub("", name): name for name in NESTED_CREDENTIAL_PARAMS}
_MAX_WORDS = max(len(_NON_ALNUM_RE.split(name)) for name in NESTED_CREDENTIAL_PARAMS)


def credential_name_in(name: str, *, ordinary: frozenset[str] = frozenset()) -> str | None:
    """The shared credential name that *name* is or contains as whole words, else ``None``.

    ``db_passphrase``, ``accessKeyId`` and ``X-Access-Key`` match; ``design`` and
    ``access_keyspace`` do not. *ordinary* holds shared names that are plain data where
    the caller looks. ``key`` and ``code`` never match (see ``NESTED_CREDENTIAL_PARAMS``).
    """
    folded = unicodedata.normalize("NFKC", name)
    words = [w for w in _NON_ALNUM_RE.split(_CAMEL_BOUNDARY_RE.sub("_", folded).lower()) if w]
    for start in range(len(words)):
        for end in range(start + 1, min(start + _MAX_WORDS, len(words)) + 1):
            found = _BY_COMPACT_NAME.get("".join(words[start:end]))
            if found is None or found in ordinary:
                continue
            if found in _WHOLE_NAME_ONLY and end - start != len(words):
                continue
            return found
    return None


def is_stored_read(context: object) -> bool:
    """True when a pydantic validation *context* marks a stored record being read back."""
    return isinstance(context, dict) and context.get(STORED_CONTEXT) is True
