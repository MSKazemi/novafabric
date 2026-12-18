"""Which of the data roots a test resolves lie outside the test tmp area."""

from __future__ import annotations

import os
from pathlib import Path


def stray_data_roots(allowed: list[Path]) -> list[str]:
    """``"<name> -> <path>"`` for each data root that is not inside one of *allowed*."""
    from novafabric._paths import default_capsule_dir, nova_home

    found = {"nova_home()": nova_home(), "default_capsule_dir()": default_capsule_dir()}
    if os.environ.get("NOVA_DATA_DIR"):
        found["NOVA_DATA_DIR"] = Path(os.environ["NOVA_DATA_DIR"])
    return [
        f"{name} -> {path}"
        for name, path in found.items()
        if not any(path.resolve().is_relative_to(root) for root in allowed)
    ]
