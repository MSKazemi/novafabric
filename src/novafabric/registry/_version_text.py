"""When two version texts name the same version.

The registry stores and looks up a version as the text it was registered with. A
version that has been in production is never reused (ADR-0312), and comparing
texts alone let ``v1.0.0`` or ``1.0`` take the place of ``1.0.0``.
"""
from __future__ import annotations

import re
from collections.abc import Iterable

# ``1`` is included: a managed prompt version is a bare integer, and ``name@1``
# also finds ``1.0.0``.
_VERSION_RE = re.compile(
    r"^v?([0-9]+(?:\.[0-9]+){0,2})(?:-([0-9A-Za-z.]+))?(?:\+([0-9A-Za-z.]+))?\Z"
)

VersionIdentity = tuple[tuple[str, ...], "tuple[str, ...] | None", "str | None"]


def _number(digits: str) -> str:
    # As text, not int(): int() refuses a number of several thousand digits.
    return digits.lstrip("0") or "0"


def version_identity(version: str) -> VersionIdentity | None:
    """What *version* names, or ``None`` when it is not a version number.

    A ``v`` prefix, a left-out minor or patch and leading zeros of a number do not
    change it. Build metadata (``+…``) does: it names another build.
    """
    match = _VERSION_RE.match(version)
    if match is None:
        return None
    core, pre, build = match.groups()
    numbers = [_number(part) for part in core.split(".")]
    numbers += ["0"] * (3 - len(numbers))
    identifiers = (
        None
        if pre is None
        else tuple(_number(p) if p.isdigit() else p for p in pre.split("."))
    )
    return tuple(numbers), identifiers, build


def other_spelling(version: str, stored: Iterable[str]) -> str | None:
    """The first of *stored* that is another text for *version*, or ``None``."""
    identity = version_identity(version)
    if identity is None:
        return None
    return next(
        (s for s in stored if s != version and version_identity(s) == identity), None
    )
