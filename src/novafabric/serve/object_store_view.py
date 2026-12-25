"""What the storage routes of ``nova serve`` read.

The statistics come from the local object store folder. The manifest chain comes
from the object store that ``NOVA_OCS_BACKEND`` names, where
:class:`~novafabric.object_capsule_store.manifest_chain.ManifestChainWriter` keeps it;
nothing is written there. Both functions do blocking work: call them off the event
loop. Each looks at no more than :data:`MAX_STORE_FILES` files or objects, and says
so when there are more.
"""

from __future__ import annotations

import asyncio
import hashlib
import heapq
import logging
import os
import time
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from novafabric import _paths
from novafabric.object_capsule_store._failure import store_failure_text
from novafabric.object_capsule_store.backend_router import (
    BackendNotConfiguredError,
    make_adapter,
)
from novafabric.object_capsule_store.models import ManifestCommit
from novafabric.object_capsule_store.worm.base import WormAdapter
from novafabric.object_capsule_store.worm.s3 import reading_until
from novafabric.serve.diff_slots import DiffSlot

log = logging.getLogger(__name__)

MAX_STORE_FILES = 100_000

#: A chain record is a few hundred bytes; a larger object is not read whole.
MAX_CHAIN_ENTRY_BYTES = 1_000_000

#: Chain reads ``nova serve`` runs at once; the next is refused, so that a slow store
#: cannot take every worker thread from the other routes.
MAX_CHAIN_READS = 4
#: Time one chain read gives the listing, and time it gives the whole read. Checked
#: between keys and fetches, and inside an object's body. A call that waits for headers
#: or for a listing is not cut: :func:`answer_manifest_chain` answers without it.
CHAIN_LISTING_SECONDS = 10.0
CHAIN_READ_SECONDS = 20.0
#: Left after it for the read to end itself, before it is answered without its thread.
CHAIN_ANSWER_GRACE_SECONDS = 2.0
#: Shorter than a writer's: a view that answers late is of no use.
_CHAIN_CLIENT_OPTIONS: dict[str, Any] = {
    "connect_timeout": 5,
    "read_timeout": 5,
    "retries": {"total_max_attempts": 2},
}

_CHAIN_LOG_PREFIX = "_capsule_log/"
#: The backends whose store can be named by settings alone (``NOVA_S3_*``).
_READABLE_BACKENDS = ("s3", "minio", "ceph_rgw")
#: Reads and checks every chain, where the store is configured.
_REBUILD_COMMAND = "nova rebuild-metadata-db --backend <kind>"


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
    """The answer of ``GET /api/storage/stats``.

    ``rebuild_source`` tells the Storage tab whether to offer the metadata rebuild. It holds
    a yes/no and a backend kind only, never a bucket, URL or path, and it is no permission:
    the rebuild route makes its own check.
    """
    from novafabric.object_capsule_store.backend_router import rebuild_source_from_environment

    backend, configured = rebuild_source_from_environment()
    return {
        **_local_store_stats(),
        "rebuild_source": {"configured": configured, "backend": backend},
    }


def _local_store_stats() -> dict[str, Any]:
    """What the local object store directory holds, as far as it can be read."""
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
            if count:  # nothing in NovaFabric writes these files: none is not "0 stored"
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


def _not_available(reason: str, *, command: bool = True) -> dict[str, Any]:
    """The answer when this server has no chain it can read: not the same as an empty one."""
    answer: dict[str, Any] = {
        "configured": False,
        "available": False,
        "entries": [],
        "unavailable_reason": reason,
    }
    if command:
        answer["command"] = _REBUILD_COMMAND
    return answer


def _chain_heads(
    adapter: WormAdapter, deadline: float
) -> tuple[list[tuple[datetime, int, str, str, str]], int, bool, bool]:
    """The newest commit key of each chain, from the listing alone.

    Returns ``(heads, nested, truncated, timed_out)``: the last two say that the
    listing stopped at the object limit or at *deadline*. A head is ``(stored_at, version,
    tenant, run_id, key)``. *nested* counts commit files under another chain's
    key path (written before tenant and run_id had to be single segments).
    """
    heads: dict[tuple[str, str], tuple[datetime, int, str, str, str]] = {}
    nested = 0
    last: tuple[str, str] | None = None
    truncated = timed_out = False
    listing = adapter.iter_objects_with_time(_CHAIN_LOG_PREFIX)
    for listed, (key, stored_at) in enumerate(listing, start=1):
        if listed > MAX_STORE_FILES:
            truncated = True
            break
        if time.monotonic() > deadline:
            timed_out = True
            break
        parts = key.split("/")
        if len(parts) < 4:
            continue
        pair = last = (parts[1], parts[2])
        if not key.endswith(".json"):  # a checkpoint is a cache, not a commit
            continue
        stem = parts[-1].removesuffix(".json")
        if len(parts) > 4 or not stem.isdecimal():
            nested += 1
            continue
        version = int(stem)
        if pair not in heads or version > heads[pair][1]:
            when = stored_at or datetime.min.replace(tzinfo=timezone.utc)
            heads[pair] = (when, version, *pair, key)
    if (truncated or timed_out) and last is not None:
        # The listing is in key order: this chain's newest version may be past the cut.
        heads.pop(last, None)
    return list(heads.values()), nested, truncated, timed_out


def _chain_entry(
    adapter: WormAdapter, version: int, tenant: str, run_id: str, key: str
) -> dict[str, Any]:
    """The commit at *key*, checked to be the one the key names.

    Raises:
        ValueError: it is too large, not a commit, or a commit of another chain.
    """
    raw = bytearray()
    for chunk in adapter.iter_object_chunks(key, 65_536):
        raw += chunk
        if len(raw) > MAX_CHAIN_ENTRY_BYTES:
            raise ValueError("chain record is too large")
    commit = ManifestCommit.model_validate_json(bytes(raw))
    if (commit.tenant, commit.run_id, commit.version) != (tenant, run_id, version):
        raise ValueError("chain record is not the one its key names")
    written = datetime.fromtimestamp(commit.timestamp_ms / 1000, tz=timezone.utc)
    return {
        # The digest the next commit of this chain would name as its predecessor.
        "hash": hashlib.sha256(commit.model_dump_json().encode()).hexdigest()[:12],
        "run_id": run_id,
        "tenant": tenant,
        "timestamp": written.isoformat(timespec="milliseconds"),
        "size_bytes": len(raw),
        "version": version,
        "operation": commit.operation,
    }


def _newest_first(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(entries, key=lambda e: e["timestamp"], reverse=True)


async def answer_manifest_chain(limit: int, slot: DiffSlot) -> dict[str, Any]:
    """:func:`read_manifest_chain` in a thread, answered in time wherever the store stalls.

    The read ends itself at its limit between records and inside an object's body. The
    wait for a response's headers, or for a listing, has no such end, so the answer is
    then given without the thread, with the entries it had. The thread cannot be stopped:
    it keeps *slot* until the store lets it go.
    """
    found: list[dict[str, Any]] = []
    try:
        async with asyncio.timeout(CHAIN_READ_SECONDS + CHAIN_ANSWER_GRACE_SECONDS):
            return await slot.hold(asyncio.to_thread(read_manifest_chain, limit, found))
    except TimeoutError:
        log.warning("manifest chain read: the store did not answer in time")
        return {
            "configured": True,
            "available": True,
            "entries": _newest_first(list(found)),
            "timed_out": True,
        }


def read_manifest_chain(
    limit: int, found: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    """The answer of ``GET /api/storage/manifest-chain``: the *limit* newest chains.

    One entry per (tenant, run_id): its newest commit. The listing gives the
    order, so no more than *limit* objects are fetched. The links between the
    commits of a chain are not checked here (``rebuild-metadata-db`` does).
    Each entry is added to *found* as it is read, for a caller that stops waiting.
    """
    backend = os.environ.get("NOVA_OCS_BACKEND") or "local"
    if backend in ("azure_blob", "gcs"):
        return _not_available(
            f"no setting names the container or bucket of the {backend} backend yet, "
            "so the chain can only be read from Python (ManifestChainWriter.read_chain)",
            command=False,
        )
    if backend not in _READABLE_BACKENDS:  # the value can be anything: it is not repeated
        return _not_available(
            "NOVA_OCS_BACKEND on this server does not name an object store "
            "(s3, minio or ceph_rgw); the chain is not kept in a folder on this host"
        )

    started = time.monotonic()
    deadline = started + CHAIN_READ_SECONDS
    try:
        adapter = make_adapter(backend, client_options=_CHAIN_CLIENT_OPTIONS)
        heads, unreadable, truncated, timed_out = _chain_heads(
            adapter, min(deadline, started + CHAIN_LISTING_SECONDS)
        )
        entries: list[dict[str, Any]] = [] if found is None else found
        failed: list[Exception] = []
        with reading_until(deadline):  # one record that drips has no other end
            for _, version, tenant, run_id, key in heapq.nlargest(limit, heads):
                if time.monotonic() > deadline:  # newest first: the older ones are left out
                    timed_out = True
                    break
                try:
                    entries.append(_chain_entry(adapter, version, tenant, run_id, key))
                except TimeoutError:  # cut off at the deadline: not a damaged record
                    timed_out = True
                    break
                except Exception as exc:  # noqa: BLE001 — one refused object is one entry
                    failed.append(exc)
        if failed:  # the store's words go to the log, never into the answer
            unreadable += len(failed)
            log.warning(
                "%d manifest chain record(s) could not be read, the last: %s",
                len(failed), store_failure_text(failed[-1]),
            )
    except BackendNotConfiguredError as exc:  # fixed text naming the missing settings
        return _not_available(str(exc))
    except ImportError:
        return _not_available(
            "the client library for this backend is not installed "
            "(pip install 'novafabric[worm-s3]')"
        )
    except Exception as exc:  # noqa: BLE001 — SDK-specific types
        log.warning("manifest chain read failed: %s", store_failure_text(exc))
        return {
            "configured": True,
            "available": True,
            "entries": [],
            "error": "could not read manifest chain",
        }
    answer: dict[str, Any] = {
        "configured": True,
        "available": True,
        "entries": _newest_first(entries),  # a copy: *found* may be read meanwhile
    }
    if unreadable:  # said, so that a shorter chain does not read as the whole
        answer["unreadable_entries"] = unreadable
    if truncated:
        answer["truncated"] = True
    if timed_out:
        answer["timed_out"] = True
    return answer
