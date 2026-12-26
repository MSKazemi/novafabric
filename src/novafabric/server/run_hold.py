"""``nova server`` holds the run directory it found, as ``nova serve`` does.

A request names a run, never a location, and the name can be made to mean something else
between finding the directory and reading it. The hold itself is
:mod:`novafabric.serve.capsule_access`; this module gives it the server's answers and adds
what a delete needs.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from novafabric._capsule_fs import (
    CapsuleRootChangedError,
    capsule_roots_held,
    check_capsule_root_pins,
)
from novafabric.serve.capsule_access import RUN_CHANGED, hold_capsule, holding_capsules
from novafabric.server.errors import ConflictError, error_response

__all__ = [
    "RUN_CHANGED",
    "RUN_CHANGED_CODE",
    "held_for_delete",
    "hold_run_directory",
    "install_run_holds",
    "run_changed_error",
]

logger = logging.getLogger(__name__)

RUN_CHANGED_CODE = "run_changed"


def run_changed_error() -> ConflictError:
    """The 409 for a run that is not the directory it was."""
    return ConflictError(RUN_CHANGED, code=RUN_CHANGED_CODE)


def hold_run_directory(cdir: Path) -> Path:
    """:func:`~novafabric.serve.capsule_access.hold_capsule`, with the server's refusal."""
    try:
        return hold_capsule(cdir)
    except HTTPException as exc:  # no longer a directory
        raise run_changed_error() from exc


@contextmanager
def held_for_delete(run_dir: Path) -> Iterator[tuple[int, int]]:
    """Hold *run_dir* while a delete checks it; yield the identity the delete must move.

    Not held to the end of the request, where a deleted run is gone by design. What is
    refused here stays here, so that a bulk delete reports it for this run alone.

    Raises:
        CapsuleRootChangedError: *run_dir* is not, or did not stay, one real directory.
    """
    with capsule_roots_held(run_dir, tell_outer=False):
        try:
            found = os.lstat(run_dir)
        except FileNotFoundError as exc:
            raise CapsuleRootChangedError(f"capsule directory {run_dir} was removed") from exc
        yield found.st_dev, found.st_ino
        check_capsule_root_pins(operation="capsule delete")


async def _run_changed(request: Request, exc: Exception) -> JSONResponse:
    logger.warning("refused: %s", exc)
    return error_response(409, RUN_CHANGED_CODE, RUN_CHANGED)


def install_run_holds(app: FastAPI) -> None:
    """Hold every run a request resolves until it is answered; 409 when one changed.

    Install before the other middleware, so that the 409 passes through all of it.
    """
    app.add_exception_handler(CapsuleRootChangedError, _run_changed)

    @app.middleware("http")
    async def hold_run_directories(request: Request, call_next: Any) -> Any:
        with holding_capsules() as changed:
            try:
                response = await call_next(request)
            except Exception:
                if not changed():
                    raise
                logger.warning("refused: a run changed while it was read", exc_info=True)
            else:
                if not changed():
                    return response
            return error_response(409, RUN_CHANGED_CODE, RUN_CHANGED)
