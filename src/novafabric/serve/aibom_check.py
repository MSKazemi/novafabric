"""Whether a capsule's ``aibom.json`` counts as coverage on ``/api/aibom/status``."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Literal

from novafabric._capsule_fs import read_required_capsule_member
from novafabric._json_depth import loads_bounded
from novafabric.capsule._manifest_write import is_sealed
from novafabric.compliance.export.aibom import AIBOMExporter

#: A larger file is not read, and does not count.
MAX_AIBOM_BYTES = 16 * 1024 * 1024
#: The time one ``/api/aibom/status`` request has: that of the console read
#: ``aibom.validate``.
STATUS_TIMEOUT_S = 10.0

AibomState = Literal["valid", "invalid", "missing"]
CoverageState = Literal["valid", "invalid", "missing", "sealed"]


class AibomDeadlineError(Exception):
    """The request's time is up. It says nothing about the file being checked."""


def _no_check() -> None:
    return None


def coverage_state(capsule_dir: Path, *, check: Callable[[], None] = _no_check) -> CoverageState:
    """:func:`aibom_state`, with a sealed capsule that has none counted apart.

    As ``nova aibom status``: it takes no new file, so its AI-BOM is written
    outside it, where this count does not look.
    """
    state = aibom_state(capsule_dir, check=check)
    return "sealed" if state == "missing" and is_sealed(capsule_dir) else state


def aibom_state(capsule_dir: Path, *, check: Callable[[], None] = _no_check) -> AibomState:
    """``valid`` is a JSON object that passes the ``nova aibom validate`` checks.

    An unreadable one (empty, corrupt, a link, a FIFO, too large, nested too deep)
    is ``invalid``. *check* is called as the checks go and raises
    :class:`AibomDeadlineError` to stop them.
    """
    try:
        text = read_required_capsule_member(
            capsule_dir / "aibom.json", operation="the dashboard", max_bytes=MAX_AIBOM_BYTES
        )
        if text is None:
            return "missing"
        errors = AIBOMExporter.validate(loads_bounded(text), check=check)
    except AibomDeadlineError:
        raise
    except Exception:  # noqa: BLE001 -- unreadable or misshapen: never counts
        return "invalid"
    return "invalid" if errors else "valid"
