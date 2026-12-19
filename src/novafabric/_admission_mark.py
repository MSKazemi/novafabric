"""The mark on a refusal that happened before the request had any effect.

``nova server`` sets it and the Python client reads it, so it lives outside both
packages: neither should have to import the other's dependencies.
"""

from __future__ import annotations

from typing import Final

#: Response header of a ``503`` whose request no handler saw.
ADMISSION_HEADER: Final[str] = "X-Nova-Admission"

#: Its one value: the server had no room. Sending the request again is safe.
ADMISSION_BUSY: Final[str] = "busy"
