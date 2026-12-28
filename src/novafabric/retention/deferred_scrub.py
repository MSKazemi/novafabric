"""Scrub the derived databases after a server's deletes, not inside the request.

It merges the search index and empties the write-ahead logs. It does not
``VACUUM``, so it reduces what is left of deleted text and may not remove all of
it. Its time grows with what is stored, not with what was deleted. A server
therefore runs it in one
background thread: deletes that arrive close together share a run, and runs are
spaced apart however many deletes arrive. What is still to do is recorded on disk
(:func:`novafabric.retention.derived.scrub_pending`, and the removal count of the
search index), so a server that stops first does it when it next starts. The
pending note stays: a sweep's ``VACUUM`` is still owed.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
from contextlib import closing
from pathlib import Path

from novafabric._paths import registry_db_path
from novafabric._sqlite_util import connect_sqlite
from novafabric.query.content_index import scrub_needed
from novafabric.retention.derived import ScrubJob, scrub_job, scrub_pending

log = logging.getLogger(__name__)

#: Seconds from a delete to its scrub, so that deletes close together share it.
DELAY_SECONDS = 2.0
#: Least seconds between two scrubs.
INTERVAL_SECONDS = 60.0
#: Runs tried again after a failed one, such as on a database in use.
RETRIES = 3


class DeferredScrub:
    """One server's pending scrub. Thread-safe."""

    def __init__(
        self, *, delay: float = DELAY_SECONDS, interval: float = INTERVAL_SECONDS
    ) -> None:
        self._delay = delay
        self._interval = interval
        self._lock = threading.Lock()
        self._hurry = threading.Event()
        self._job: ScrubJob | None = None
        self._thread: threading.Thread | None = None

    def request(self, registry_path: Path | None = None) -> None:
        """Scrub soon. Never raises: the delete that asks has already happened."""
        try:
            job = scrub_job(registry_path)  # here: the thread reads no environment
            with self._lock:
                self._job = job
                if self._thread is None:
                    thread = threading.Thread(target=self._run, name="nova-scrub", daemon=True)
                    thread.start()
                    self._thread = thread
        except (OSError, RuntimeError) as exc:
            log.warning("retention: deleted text stays until the next scrub: %s", exc)

    def request_if_pending(self, registry_path: Path | None = None) -> None:
        """At server start: finish what an earlier process did not."""
        registry = registry_path or registry_db_path()
        try:
            due = scrub_pending()
            if not due and registry.is_file():
                with closing(connect_sqlite(registry)) as conn:
                    due = scrub_needed(conn)
        except (OSError, sqlite3.Error) as exc:
            log.warning("retention: could not see whether a scrub is due: %s", exc)
            return
        if due:
            self.request(registry_path)

    def drain(self, timeout: float) -> bool:
        """Run what is waiting now; False if it has not finished within *timeout*."""
        with self._lock:
            thread = self._thread
        if thread is None:
            return True
        self._hurry.set()
        thread.join(timeout)
        self._hurry.clear()
        return not thread.is_alive()

    def _run(self) -> None:
        pause = self._delay
        failed = 0
        while True:
            self._hurry.wait(pause)
            with self._lock:
                job, self._job = self._job, None
                if job is None:
                    self._thread = None
                    return
            failed = failed + 1 if job.run() else 0
            if failed > RETRIES:
                failed = 0  # given up: the next delete, or the next start, tries again
            elif failed:
                with self._lock:
                    self._job = self._job or job
            pause = self._interval
