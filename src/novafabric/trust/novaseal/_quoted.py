# Copyright 2024 NovaFabric Contributors
# SPDX-License-Identifier: Apache-2.0
"""Quote a value of a capsule in an error only when it has its expected form.

``log-entry.json`` and the DSSE envelope are outside the signature, so anyone who
holds a capsule can write anything into them. A verification error is read by
people, API clients and model-driven clients, so a value that is not what the
field holds is not repeated to them.
"""

from __future__ import annotations

import re
from typing import Final

NOT_WELL_FORMED: Final[str] = "(not well formed)"

#: A SHA-256 as the log records it, with or without its algorithm name.
SHA256_HEX: Final[re.Pattern[str]] = re.compile(r"(?:sha256:)?[0-9a-f]{64}")
#: A DSSE ``payloadType``: a media type, which cannot hold a path or an address.
MEDIA_TYPE: Final[re.Pattern[str]] = re.compile(r"(?:application|text)/[A-Za-z0-9.+_-]{1,100}")
#: A file name: one path segment, no space.
FILE_NAME: Final[re.Pattern[str]] = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")


def quoted(value: object, form: re.Pattern[str] | None = None) -> str:
    """``repr(value)`` for null, a number, a boolean or text matching *form*;
    :data:`NOT_WELL_FORMED` for anything else."""
    if value is None or isinstance(value, int | float):
        return repr(value)
    if isinstance(value, str) and form is not None and form.fullmatch(value):
        return repr(value)
    return NOT_WELL_FORMED
