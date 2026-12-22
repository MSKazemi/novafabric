"""Lend a stored capsule to a route that needs it as a directory.

A route that reads a capsule as files (evidence export, seal verification) gets
its directory from :meth:`~novafabric.server.capsule_store.CapsuleStore.materialize`
when the capsules are not in the server's own capsule directory. The lent
directory is a temporary copy that the store has checked file by file (size,
digest, run id, seal); it is removed when the ``with`` block ends, also on an
error. A store that cannot answer or whose capsule fails a check raises, and
the server answers 503 or 500: never "not found", never partial content.

Only the filesystem store hands out a path of the server's own capsule
directory. Any other store goes through :func:`lend_capsule`, so a route never
falls back to a local directory that happens to hold the same run id.
"""

from __future__ import annotations

from contextlib import AbstractContextManager
from pathlib import Path

from starlette.concurrency import run_in_threadpool

from novafabric._safe_path import PathEscapeError, UnsafePathSegmentError
from novafabric.serve.refusal_text import path_refusal
from novafabric.server.capsule_store import CapsuleStore, FilesystemCapsuleStore
from novafabric.server.errors import BadRequestError


def keeps_capsules_locally(store: CapsuleStore) -> bool:
    """True for the store whose capsules are directories of the server's capsule directory."""
    return isinstance(store, FilesystemCapsuleStore)


async def lend_capsule(
    store: CapsuleStore, run_id: str, *, field: str = "run_id"
) -> AbstractContextManager[Path]:
    """The checked, temporary copy of *run_id* as a context manager yielding its directory.

    Raises:
        BadRequestError: *run_id* is not a safe id.
        CapsuleNotStoredError: nothing is stored under *run_id*.
        CapsuleStoreUnavailableError: the store did not answer (503).
        CapsuleStoreIntegrityError: what is stored fails a check (500).
    """
    try:
        return await run_in_threadpool(store.materialize, run_id)
    except (UnsafePathSegmentError, PathEscapeError) as exc:
        raise BadRequestError(path_refusal(exc, field=field)) from exc
