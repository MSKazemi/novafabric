"""How the dashboard's query routes read the capsule store: one at a time, and bounded.

``POST /api/query``, ``/api/filter/{runs,suggest}`` and a widget's data all scan the same
row index. A server with read limits (ADR-0339; a shared one has them by default) scans at
most :data:`MAX_QUERY_RUNS` runs and :data:`MAX_QUERY_ROWS` model calls and scores for one
request, and holds each run to those limits before it parses it.

A run is parsed once and then kept in the row cache. A request adds at most
:data:`MAX_NEW_RUNS` runs to it; when more are needed, one background job adds the rest,
and the client is told how far it is.
"""

from __future__ import annotations

import asyncio
import logging
import math
import sys
import threading
import time
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, TypeVar

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse

from novafabric.query.cache import CapsuleScan, RunDateStore, ScanLimits, UnfinishedScan
from novafabric.query.errors import QueryError, QueryIndexError, QueryNotReadyError
from novafabric.query.indexer import INDEXED_FILENAMES
from novafabric.serve.diff_limits import whole_file_detail

#: Runs one request looks at, after those older than its window are left out.
MAX_QUERY_RUNS = 10_000
#: Model calls and scores one request reads. Measured 2026-12-24: 100,000 of them in 5,000
#: runs take about 5 s of CPU and 25 MB on a laptop.
MAX_QUERY_ROWS = 200_000
#: Runs one request adds to the index. A background job adds the others.
MAX_NEW_RUNS = 2_000
#: ``Retry-After`` while the job runs: a quarter of the time it still needs, within these.
MIN_RETRY_S, MAX_RETRY_S = 1, 15
#: After a job whose rows could not be saved, the time until another one is started.
UNSAVED_PAUSE_S = 60.0

Bounds = tuple[int, int, int, int, int]
T = TypeVar("T")
logger = logging.getLogger(__name__)


class QueryIndexingError(HTTPException):
    """503: the index is being filled. The body also says how far, in ``indexing``."""

    def __init__(self, done: int, total: int, retry_after_s: int) -> None:
        super().__init__(
            status_code=503,
            detail=f"the query index is being built: {done:,} of {total:,} runs are in it. "
            f"Ask again in {retry_after_s} s",
            headers={"Retry-After": str(retry_after_s)},
        )
        self.done = done
        self.total = total


async def query_indexing_response(_request: Request, exc: Exception) -> JSONResponse:
    """The exception handler of :class:`QueryIndexingError`."""
    assert isinstance(exc, QueryIndexingError)
    body: dict[str, Any] = {
        "detail": exc.detail,
        "indexing": {"done": exc.done, "total": exc.total},
    }
    return JSONResponse(status_code=exc.status_code, content=body, headers=exc.headers)


@dataclass
class _Job:
    """The one scan that fills the index, and how far it is."""

    done: int
    total: int
    first: int = field(init=False)
    started: float = field(default_factory=time.monotonic)

    def __post_init__(self) -> None:
        self.first = self.done

    def note(self, done: int, total: int) -> None:
        self.done, self.total = max(self.done, done), total

    def retry_after_s(self) -> int:
        added = self.done - self.first
        if added <= 0:
            return MIN_RETRY_S
        left_s = (self.total - self.done) * (time.monotonic() - self.started) / added
        return min(max(math.ceil(left_s / 4), MIN_RETRY_S), MAX_RETRY_S)


class QueryReads:
    """Runs the scans of one server, off the event loop, so their memory does not add up.

    At most two are read at a time: the one of a request, and the job that fills the index.
    """

    def __init__(self, bounds_for: Callable[[Mapping[str, str]], Bounds | None]) -> None:
        self._bounds_for = bounds_for
        self._thread = ThreadPoolExecutor(max_workers=1, thread_name_prefix="nova-query")
        self._damaged: dict[str, tuple[str, list[list[str]], str]] = {}
        #: Also for other reads of the same runs.
        self.dates = RunDateStore()
        self._lock = threading.Lock()
        self._job: _Job | None = None
        self._unsaved_at: float | None = None

    async def run(self, request: Request, work: Callable[[ScanLimits | None], T]) -> T:
        """*work* with the scan limits of *request*, after the scans before it.

        Raises:
            QueryIndexingError: 503 with ``Retry-After`` while the index is being filled.
            HTTPException: 503 without it when the index cannot be saved.
        """
        bounds = self._bounds_for(request.headers)

        def scan() -> T:
            limits = self._limits(bounds)
            try:
                return work(limits)
            finally:
                if limits is not None and limits.unfinished is not None:
                    self._start_job(limits, limits.unfinished)

        try:
            return await asyncio.get_running_loop().run_in_executor(self._thread, scan)
        except QueryNotReadyError as exc:
            job = self._job
            if job is None and self._unsaved_at is not None:
                raise HTTPException(
                    status_code=503,
                    detail="the query index could not be saved on the server, so a query over "
                    f"these {exc.total:,} runs has no answer. Check that the server can write to "
                    "its NovaFabric home folder and that the disk is not full",
                ) from exc
            raise QueryIndexingError(
                exc.done, exc.total, MIN_RETRY_S if job is None else job.retry_after_s()
            ) from exc

    def _start_job(self, limits: ScanLimits, missing: UnfinishedScan) -> None:
        """Index the runs a request had to leave, unless a job is running."""
        with self._lock:
            now = time.monotonic()
            paused = self._unsaved_at is not None and now - self._unsaved_at < UNSAVED_PAUSE_S
            if self._job is not None or paused:
                return
            job = self._job = _Job(*limits.reached)
        threading.Thread(
            target=self._fill, args=(job, limits, missing), name="nova-query-index", daemon=True
        ).start()

    def _fill(self, job: _Job, limits: ScanLimits, missing: UnfinishedScan) -> None:
        """Scan what *missing* would have, in its order, so that it finds all of it indexed.

        The scan stops at the row limit, as the request then does with a 422.
        """
        saved = True
        try:
            scan = CapsuleScan(
                missing.capsule_dir,
                limits=replace(
                    limits,
                    new_capsules=limits.capsules,
                    new_bytes=sys.maxsize,
                    filling=None,
                    unfinished=None,
                ),
                since_epoch=missing.since_epoch,
                newest_first=missing.newest_first,
                progress=job.note,
                write_wait_s=5.0,
            )
            try:
                for _ in scan:
                    pass
            except QueryError as exc:
                logger.info("query index job stopped: %s", exc)
            saved = scan.saved
        except Exception:  # the thread has no caller; the next request reports or retries
            logger.exception("query index job failed")
            saved = False
        finally:
            with self._lock:
                self._job = None
                self._unsaved_at = None if saved else time.monotonic()

    def _limits(self, bounds: Bounds | None) -> ScanLimits | None:
        if bounds is None:
            return None
        most_bytes = bounds[1]
        job = self._job
        return ScanLimits(
            capsules=MAX_QUERY_RUNS,
            rows=MAX_QUERY_ROWS,
            new_capsules=MAX_NEW_RUNS if job is None else 0,
            new_bytes=most_bytes,
            capsule_bytes=most_bytes,
            check=lambda capsule_dir: _hold(capsule_dir, bounds),
            damaged=self._damaged,
            dates=self.dates,
            filling=None if job is None else (job.done, job.total),
        )


def _hold(capsule_dir: Path, bounds: Bounds) -> None:
    """Refuse a run whose indexed files, or stored scores, are over a read limit."""
    from novafabric.diff._engine import ComparisonTooLargeError, ReadLimits
    from novafabric.eval.score_store import stored_score_files
    from novafabric.serve.run_detail_read import check_files

    limits = ReadLimits(*bounds)
    try:
        check_files(capsule_dir, limits, INDEXED_FILENAMES)
        home, stored = stored_score_files(capsule_dir)
        check_files(home, limits, stored)
    except ComparisonTooLargeError as exc:
        raise QueryIndexError(
            whole_file_detail(exc.measure, exc.limit, exc.file or "a capsule file")
        ) from exc
