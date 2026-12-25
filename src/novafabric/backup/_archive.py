"""Opening a backup set: the one place that decides how much of its headers is read."""

from __future__ import annotations

import tarfile
from pathlib import Path

from novafabric._bounded_tar import bounded_tarinfo


def open_set(path: Path) -> tarfile.TarFile:
    """The backup set at *path*, for reading, with its extended headers bounded.

    A set is read before its signature is checked. Every entry of a real one has an
    extended header and a set may hold any number of entries, so the bound on all of them
    together grows with the size of the file.

    Raises:
        tarfile.TarError: not a ``.tar.gz``, or its first header is over a bound. A later
            one raises when the set is read (:class:`~novafabric._bounded_tar.TarHeaderError`).
        OSError: the file cannot be read.
    """
    tarinfo = bounded_tarinfo(archive_bytes=path.stat().st_size)
    return tarfile.open(path, "r:gz", tarinfo=tarinfo)
