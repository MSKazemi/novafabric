"""Whether a capsule's ``aibom.json`` counts as coverage on ``/api/aibom/status``."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Literal

from novafabric._capsule_fs import read_required_capsule_member
from novafabric.compliance.export.aibom import AIBOMExporter

#: A larger file is not read, and does not count.
MAX_AIBOM_BYTES = 16 * 1024 * 1024

AibomState = Literal["valid", "invalid", "missing"]


def aibom_state(capsule_dir: Path) -> AibomState:
    """``valid`` is a JSON object that passes the ``nova aibom validate`` checks.

    An unreadable one (empty, corrupt, a link, a FIFO, too large) is ``invalid``.
    """
    try:
        text = read_required_capsule_member(
            capsule_dir / "aibom.json", operation="the dashboard", max_bytes=MAX_AIBOM_BYTES
        )
        if text is None:
            return "missing"
        errors = AIBOMExporter.validate(json.loads(text))
    except Exception:  # noqa: BLE001 -- unreadable or misshapen: never counts
        return "invalid"
    return "invalid" if errors else "valid"
