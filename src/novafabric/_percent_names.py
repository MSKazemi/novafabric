"""Parameter names written with percent escapes, read as the receiver reads them.

libpq and web servers decode ``?pass%77ord=`` to ``password``. A mask that
compares names as written misses it, so each mask decodes the name first.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from urllib.parse import unquote

__all__ = ["decode_parameter_names"]

# A name holding "%", after "?", "&", ";", "#" or a JSON-escaped "&" (``\u0026``) and
# before "=". The first run stops at the first "%", neither run passes a separator, and
# both are possessive, so the scan stays linear.
_ENCODED_NAME = re.compile(
    r"(?:(?<=[?&;#])|(?<=\\u0026))"
    r"(?:[^?&;=#\s\"'%\\]++|\\(?!u0026))*+%(?:[^?&;=#\s\"'\\]++|\\(?!u0026))*+(?==)"
)


def decode_parameter_names(text: str, is_secret: Callable[[str], object]) -> str:
    """*text* with each percent-encoded parameter name *is_secret* accepts written out.

    Decoded once, as the receiver decodes it. Other names, and every value, stay
    as they were.
    """
    if "%" not in text:
        return text

    def _written_out(match: re.Match[str]) -> str:
        name = unquote(match[0])
        return name if is_secret(name) else match[0]

    return _ENCODED_NAME.sub(_written_out, text)
