"""Opening a backup set: the one place that decides how much of it is read."""

from __future__ import annotations

import json
import tarfile
from pathlib import Path
from typing import Any

from novafabric._bounded_tar import bounded_tarinfo
from novafabric.backup import models
from novafabric.evidence.bundle_verify import check_json_size

#: How much larger than its set a manifest may be. ``gzip`` can reach about 1,000.
MANIFEST_BYTES_PER_ARCHIVE_BYTE = 256

#: The keys one object of a manifest may hold. Schema validation keeps an error for each.
MAX_MANIFEST_OBJECT_KEYS = 1000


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


def manifest_limits(archive_bytes: int) -> tuple[int, int]:
    """The most bytes and JSON values read of a manifest in a set of *archive_bytes*.

    For ``manifest.json`` and the object-store listing. A manifest grows with the number
    of files, and so does the set, so the bound grows with the file. Few sets come near
    it: the manifest is about 15 times the set for many empty files with one content.
    Empty files with very long names that JSON escapes can pass it, so ``create`` checks
    what it wrote with :func:`check_readable`. A value takes more than 8 bytes of a real
    manifest.
    """
    most = max(models.MANIFEST_BYTES_FLOOR, MANIFEST_BYTES_PER_ARCHIVE_BYTE * archive_bytes)
    return most, most // 8


class ManifestLimitError(ValueError):
    """A manifest is over what is read of it; the message begins with its name."""


def check_manifest_values(raw: bytes, most: int, name: str = "manifest.json") -> None:
    """Refuse a manifest that would parse into more than *most* JSON values.

    Raises:
        ManifestLimitError: it holds more.
    """
    # Every value but the first follows a "," or is the first in a "[" or "{", so this
    # count is never too low. It also counts those in strings; then the scan decides.
    # The scan alone would make reading a large set several times slower.
    if raw.count(b",") + raw.count(b"[") + raw.count(b"{") >= most:
        try:
            check_json_size(raw, most)
        except ValueError as exc:
            raise ManifestLimitError(f"{name} {exc}") from None


def load_manifest_json(raw: bytes, most_values: int, name: str = "manifest.json") -> Any:
    """*raw* parsed, within the value and key limits.

    Schema validation stops at the first bad row of a list, but keeps an error for every
    unknown key of an object, so an object with more keys than any set has is refused.

    Raises:
        ManifestLimitError: over a limit.
        ValueError: not UTF-8 JSON.
        RecursionError: nested too deeply.
    """
    check_manifest_values(raw, most_values, name)

    def bounded(found: dict[str, Any]) -> dict[str, Any]:
        if len(found) > MAX_MANIFEST_OBJECT_KEYS:
            raise ManifestLimitError(
                f"{name} holds an object of more than {MAX_MANIFEST_OBJECT_KEYS} keys"
            )
        return found

    return json.loads(raw, object_hook=bounded)


def check_readable(raw: bytes, archive_bytes: int, name: str = "manifest.json") -> None:
    """Refuse a manifest that would not be read back from a set of *archive_bytes*.

    Raises:
        ManifestLimitError: over a limit of :func:`manifest_limits`.
    """
    most, most_values = manifest_limits(archive_bytes)
    if len(raw) > most:
        raise ManifestLimitError(
            f"{name} is {len(raw)} bytes, more than the {most} that is read of it in a "
            f"set of {archive_bytes} bytes"
        )
    check_manifest_values(raw, most_values, name)
