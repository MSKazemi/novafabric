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


def real_state_dirs() -> tuple[Path, ...]:
    """The account's own NovaFabric state directories, as the process started with them.

    Read at import, before any fixture changes the environment: the XDG default under the
    real home (taken from ``pwd``, not ``$HOME``) and the XDG variable's directory if the
    shell exports one.
    """
    import pwd

    real_home = Path(pwd.getpwuid(os.getuid()).pw_dir)
    dirs = [real_home / ".local" / "share" / "novafabric"]
    xdg = os.environ.get("XDG_DATA_HOME", "")
    if xdg and Path(xdg).is_absolute() and Path(xdg) / "novafabric" not in dirs:
        dirs.append(Path(xdg) / "novafabric")
    return tuple(dirs)


def state_files(dirs: tuple[Path, ...]) -> frozenset[Path]:
    """Every regular file under *dirs*."""
    return frozenset(p for d in dirs for p in d.rglob("*") if p.is_file())
