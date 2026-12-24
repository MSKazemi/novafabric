"""How the dashboard's query routes read the capsule store: one at a time, and bounded.

``POST /api/query``, ``/api/filter/{runs,suggest}`` and a widget's data all scan the same
row index. A server with read limits (ADR-0339; a shared one has them by default) scans at
most :data:`MAX_QUERY_RUNS` runs and :data:`MAX_QUERY_ROWS` model calls and scores for one
request, and holds each run to those limits before it parses it.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import TypeVar

from fastapi import HTTPException, Request

from novafabric.query.cache import ScanLimits
from novafabric.query.errors import QueryIndexError, QueryNotReadyError
from novafabric.query.indexer import INDEXED_FILENAMES
from novafabric.serve.diff_limits import whole_file_detail

#: Runs one request looks at, after those older than its window are left out.
MAX_QUERY_RUNS = 10_000
#: Model calls and scores one request reads. Measured 2026-12-24: 100,000 of them in 5,000
#: runs take about 5 s of CPU and 25 MB on a laptop.
MAX_QUERY_ROWS = 200_000
#: Runs one request adds to the index. The next request goes on from there.
MAX_NEW_RUNS = 2_000

Bounds = tuple[int, int, int, int, int]
T = TypeVar("T")


class QueryReads:
    """Runs the scans of one server, off the event loop, so their memory does not add up."""

    def __init__(self, bounds_for: Callable[[Mapping[str, str]], Bounds | None]) -> None:
        self._bounds_for = bounds_for
        self._thread = ThreadPoolExecutor(max_workers=1, thread_name_prefix="nova-query")
        self._damaged: dict[str, tuple[str, list[list[str]], str]] = {}

    async def run(self, request: Request, work: Callable[[ScanLimits | None], T]) -> T:
        """*work* with the scan limits of *request*, after the scans before it.

        Raises:
            HTTPException: 503 with ``Retry-After`` while the index is being filled.
        """
        limits = self._limits(self._bounds_for(request.headers))
        try:
            return await asyncio.get_running_loop().run_in_executor(self._thread, work, limits)
        except QueryNotReadyError as exc:
            raise HTTPException(
                status_code=503, detail=str(exc), headers={"Retry-After": "1"}
            ) from exc

    def _limits(self, bounds: Bounds | None) -> ScanLimits | None:
        if bounds is None:
            return None
        most_bytes = bounds[1]
        return ScanLimits(
            capsules=MAX_QUERY_RUNS,
            rows=MAX_QUERY_ROWS,
            new_capsules=MAX_NEW_RUNS,
            new_bytes=most_bytes,
            capsule_bytes=most_bytes,
            check=lambda capsule_dir: _hold(capsule_dir, bounds),
            damaged=self._damaged,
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
