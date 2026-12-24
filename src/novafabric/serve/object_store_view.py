"""What the storage routes of ``nova serve`` read from the local object store.

Both functions do blocking file work: call them off the event loop. Each looks at
no more than :data:`MAX_STORE_FILES` files, and says so when the store holds more
rather than answering from part of it.
"""

from __future__ import annotations

import heapq
import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from novafabric import _paths

MAX_STORE_FILES = 100_000

#: What is read from the end of a manifest file: its last record is a few hundred bytes.
_TAIL_BYTES = 1_000_000


class TooManyStoreFilesError(Exception):
    """The store holds more files of one kind than a request looks at."""


def _matching(directory: Path, prefix: str, suffix: str) -> Iterator[Path]:
    """The entries of *directory* named ``prefix*suffix``, without listing them all first."""
    found = 0
    try:
        with os.scandir(directory) as entries:
            for entry in entries:
                if entry.name.startswith(prefix) and entry.name.endswith(suffix):
                    found += 1
                    if found > MAX_STORE_FILES:
                        raise TooManyStoreFilesError(f"over {MAX_STORE_FILES} files")
                    yield Path(entry.path)
    except (NotADirectoryError, PermissionError):
        return  # as Path.glob: nothing to list


def read_storage_stats() -> dict[str, Any]:
    """The answer of ``GET /api/storage/stats``."""
    backend_type = os.environ.get("NOVA_OBJECT_STORE_BACKEND", "local-wal")
    configured = (
        os.environ.get("NOVA_OBJECT_STORE_PATH") is not None
        or os.environ.get("NOVA_S3_BUCKET") is not None
    )
    if not configured:
        return {"configured": False, "backend_type": backend_type}

    stats: dict[str, Any] = {
        "configured": True,
        "backend_type": backend_type,
        "total_chunks": None,
        "total_size_bytes": None,
        "worm_score": None,
        "manifest_chain_head": None,
        "last_put_p99_ms": None,
    }
    try:
        wal_path = _paths.object_store_dir()
        if wal_path.exists():
            count = size = 0
            for chunk in _matching(wal_path, "", ".chunk"):
                size += chunk.stat().st_size
                count += 1
            stats["total_chunks"] = count
            stats["total_size_bytes"] = size
    except TooManyStoreFilesError:
        stats["error"] = "too many chunk files to total"
    except Exception:  # noqa: BLE001
        return {
            "configured": True,
            "backend_type": backend_type,
            "error": "could not load stats",
        }
    return stats


def _last_line(path: Path) -> str:
    """The last line of *path* that is not blank, from its last ``_TAIL_BYTES``.

    Raises:
        ValueError: that line does not fit in them.
    """
    with path.open("rb") as handle:
        size = handle.seek(0, os.SEEK_END)
        handle.seek(max(0, size - _TAIL_BYTES))
        lines = handle.read(_TAIL_BYTES).rstrip().replace(b"\r", b"\n").split(b"\n")
    if len(lines) == 1 and size > _TAIL_BYTES:
        raise ValueError("the last line is too long to read")
    return lines[-1].decode("utf-8")


def read_manifest_chain(limit: int) -> dict[str, Any]:
    """The answer of ``GET /api/storage/manifest-chain``: the *limit* newest files.

    Every manifest file is statted once to find the newest ones (their names carry
    no order), but only *limit* of them are held and read.
    """
    wal_path = _paths.object_store_dir()
    if not wal_path.exists():
        return {"configured": False, "entries": []}

    try:
        newest = heapq.nlargest(
            limit,
            _matching(wal_path, "manifest_", ".jsonl"),
            key=lambda p: (p.stat().st_mtime, p.name),
        )
        entries: list[dict[str, Any]] = []
        unreadable = 0
        for mf in newest:
            try:
                line = _last_line(mf)
                if line:
                    record = json.loads(line)
                    entries.append({
                        "hash": record.get("hash", mf.stem)[:12],
                        "run_id": record.get("run_id", ""),
                        "timestamp": record.get("timestamp", ""),
                        "size_bytes": record.get("size_bytes", mf.stat().st_size),
                    })
            except Exception:  # noqa: BLE001
                unreadable += 1
        answer: dict[str, Any] = {"configured": True, "entries": entries}
        if unreadable:  # said, so that a shorter chain does not read as the whole
            answer["unreadable_entries"] = unreadable
        return answer
    except TooManyStoreFilesError:
        return {
            "configured": True,
            "entries": [],
            "error": "too many manifest files to order",
        }
    except Exception:  # noqa: BLE001
        return {"configured": True, "entries": [], "error": "could not read manifest chain"}
