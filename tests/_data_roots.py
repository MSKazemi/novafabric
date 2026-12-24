"""Which of the data roots a test resolves lie outside the test tmp area."""

from __future__ import annotations

import os
from pathlib import Path

#: The throwaway ``HOME`` of this test process, set by ``tests/conftest.py``. A root under it
#: is a default location that no test chose.
PROCESS_HOME: Path | None = None


def _real(path: Path) -> Path:
    """*path* without links. ``Path.resolve`` raises on a link loop, which a test may set up."""
    return Path(os.path.realpath(path))


def stray_data_roots(allowed: list[Path]) -> list[str]:
    """``"<name> -> <path>"`` for each data root outside *allowed*, or under :data:`PROCESS_HOME`."""
    from novafabric._paths import default_capsule_dir, nova_home

    found = {"nova_home()": nova_home(), "default_capsule_dir()": default_capsule_dir()}
    if os.environ.get("NOVA_DATA_DIR"):
        found["NOVA_DATA_DIR"] = Path(os.environ["NOVA_DATA_DIR"])
    return [
        f"{name} -> {path}"
        for name, path in found.items()
        if not any(_real(path).is_relative_to(root) for root in allowed)
        or (PROCESS_HOME is not None and _real(path).is_relative_to(PROCESS_HOME))
    ]


def real_state_dirs() -> tuple[Path, ...]:
    """The account's own NovaFabric state directories, as the process started with them.

    Read at import, before any fixture changes the environment: the default locations under
    the real home (taken from ``pwd``, not ``$HOME``) and the XDG variable's directory if the
    shell exports one.
    """
    import pwd

    real_home = Path(pwd.getpwuid(os.getuid()).pw_dir)
    dirs = [
        real_home / ".local" / "share" / "novafabric",
        real_home / ".novafabric",
        real_home / ".config" / "novafabric",
    ]
    xdg = os.environ.get("XDG_DATA_HOME", "")
    if xdg and Path(xdg).is_absolute() and Path(xdg) / "novafabric" not in dirs:
        dirs.append(Path(xdg) / "novafabric")
    return tuple(dirs)


def state_files(dirs: tuple[Path, ...]) -> dict[Path, tuple[int, int]]:
    """Every regular file under *dirs*, with its size and modification time (ns)."""
    seen: dict[Path, tuple[int, int]] = {}
    for directory in dirs:
        for path in directory.rglob("*"):
            try:
                info = path.stat()
            except OSError:
                continue
            if path.is_file():
                seen[path] = (info.st_size, info.st_mtime_ns)
    return seen


def changed_state_files(
    before: dict[Path, tuple[int, int]], after: dict[Path, tuple[int, int]]
) -> list[str]:
    """Files added, or whose size or mtime changed, between two :func:`state_files` reads."""
    return sorted(
        f"{path} ({'added' if path not in before else 'changed'})"
        for path, stamp in after.items()
        if before.get(path) != stamp
    )
