"""What counts as a supplied value in the public-register crosswalks.

The Annex VIII and transparency-register crosswalks take per-field maps from an
operator document. A key that is present but null or blank (``"tool_contact": ""``,
a template left unfilled) used to count as a backed field: it was emitted with no
value and left out of the manual-completion list, so the DRAFT looked complete.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def supplied(values: Mapping[str, Any], name: str) -> bool:
    """True when *values* holds a non-blank entry for *name*.

    ``None`` and strings that are empty or whitespace-only are not supplied. Any
    other value counts, so a wrong type still reaches the model's own validation
    and is refused there rather than silently dropped.
    """
    if name not in values:
        return False
    value = values[name]
    if value is None:
        return False
    return not (isinstance(value, str) and not value.strip())
