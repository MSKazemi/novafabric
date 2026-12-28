"""Background capsule watcher — populates runs_cache from the filesystem.

Two backends:
- PollingBackend (default, zero extra deps) — incremental directory scan
- WatchdogBackend (optional, ``pip install novafabric[watch]``) — inotify/FSEvents/kqueue

Settings resolve as **explicit argument (CLI flag) > environment > default**
(:func:`resolve_watcher_settings`):

- backend: ``--backend`` > ``NOVA_WATCHER_BACKEND`` > ``auto``
  (``auto`` | ``polling`` | ``watchdog``);
- poll interval: ``--interval`` > ``NOVA_WATCHER_INTERVAL`` > ``2.0`` seconds.

An unknown backend or a non-positive / non-finite interval raises
:class:`WatcherConfigError` naming where the value came from. Until audit
L27/L30 an unknown backend silently became ``auto`` and the environment
overrode an explicit flag.
"""
from __future__ import annotations

import logging
import math
import os
import queue
import sqlite3
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol

from novafabric._capsule_fs import (
    check_capsule_root_pins,
    is_capsule_regular_file,
    resolve_capsule_root,
)
from novafabric._safe_path import (
    PathEscapeError,
    UnsafePathSegmentError,
    require_path_segment,
    resolve_inside,
)

logger = logging.getLogger(__name__)

BACKEND_ENV = "NOVA_WATCHER_BACKEND"
INTERVAL_ENV = "NOVA_WATCHER_INTERVAL"
VALID_BACKENDS: tuple[str, ...] = ("auto", "polling", "watchdog")
DEFAULT_BACKEND = "auto"
DEFAULT_INTERVAL = 2.0

SettingSource = Literal["flag", "env", "default"]


class WatcherConfigError(ValueError):
    """A capsule-watcher backend or interval setting is not usable."""


@dataclass(frozen=True)
class WatcherSettings:
    """The effective watcher settings and where each one came from."""

    backend: str
    interval: float
    backend_source: SettingSource
    interval_source: SettingSource


def _where(source: SettingSource, flag: str, env: str) -> str:
    return flag if source == "flag" else env


def _check_backend(raw: str, source: SettingSource) -> str:
    value = raw.strip().lower()
    if value not in VALID_BACKENDS:
        raise WatcherConfigError(
            f"unknown capsule-watcher backend {raw!r} from "
            f"{_where(source, '--backend', BACKEND_ENV)}; "
            f"choose one of: {', '.join(VALID_BACKENDS)}"
        )
    return value


def _check_interval(raw: str | float, source: SettingSource) -> float:
    where = _where(source, "--interval", INTERVAL_ENV)
    try:
        value = float(raw)
    except (TypeError, ValueError):
        raise WatcherConfigError(
            f"capsule-watcher interval {raw!r} from {where} is not a number of seconds"
        ) from None
    if not math.isfinite(value) or value <= 0:
        raise WatcherConfigError(
            f"capsule-watcher interval {raw!r} from {where} must be a finite number > 0"
        )
    return value


def resolve_watcher_settings(
    backend: str | None = None, interval: float | None = None
) -> WatcherSettings:
    """Resolve backend + interval: explicit argument > environment > default.

    ``None`` means "not given explicitly". Raises :class:`WatcherConfigError`
    for an unknown backend or an unusable interval, whatever its source — a
    typo is refused rather than silently replaced with ``auto``.
    """
    b_source: SettingSource
    if backend is not None:
        b_raw, b_source = backend, "flag"
    elif BACKEND_ENV in os.environ:
        b_raw, b_source = os.environ[BACKEND_ENV], "env"
    else:
        b_raw, b_source = DEFAULT_BACKEND, "default"

    i_source: SettingSource
    i_raw: str | float
    if interval is not None:
        i_raw, i_source = interval, "flag"
    elif INTERVAL_ENV in os.environ:
        i_raw, i_source = os.environ[INTERVAL_ENV], "env"
    else:
        i_raw, i_source = DEFAULT_INTERVAL, "default"

    return WatcherSettings(
        backend=_check_backend(b_raw, b_source),
        interval=_check_interval(i_raw, i_source),
        backend_source=b_source,
        interval_source=i_source,
    )


# ── helpers ───────────────────────────────────────────────────────────────


def _note_unreadable(conn: sqlite3.Connection, capsule_path: Path, exc: Exception) -> None:
    """A capsule whose manifest cannot be read: not listed, and searches say so."""
    from novafabric.query.content_index import note_unreadable_capsule  # noqa: PLC0415

    logger.warning(
        "capsule watcher: skipped capsule %s: capsule.yaml unreadable: %s",
        capsule_path.name, type(exc).__name__,
    )
    note_unreadable_capsule(conn, capsule_path)


def _manifest_to_summary(capsule_path: Path, m: dict[str, Any]) -> dict[str, Any]:
    """Convert a capsule.yaml dict to a runs_cache-compatible summary dict."""
    from novafabric.registry.runs_cache import manifest_run_id  # noqa: PLC0415
    from novafabric.serve.capsule_loader import UNREADABLE_STATUS  # noqa: PLC0415

    # A held capsule is checked and keeps its name, never where a link now leads.
    path = str(resolve_capsule_root(capsule_path, operation="capsule ingest"))
    run_id = manifest_run_id(m, capsule_path.name)
    if run_id is None:  # listed under its directory, as index_runs lists it
        return {"run_id": capsule_path.name, "status": UNREADABLE_STATUS, "capsule_path": path}
    return {
        "run_id": run_id,
        "status": m.get("status"),
        "created_at": m.get("created_at"),
        "finished_at": m.get("finished_at"),
        "duration_ms": m.get("duration_ms"),
        "exit_code": m.get("exit_code"),
        "model_call_count": m.get("model_call_count", 0),
        "tool_call_count": m.get("tool_call_count", 0),
        "mutating_tool_count": m.get("mutating_tool_count", 0),
        "command": m.get("command", []),
        "novafabric_version": m.get("novafabric_version"),
        "capsule_path": path,
    }


# ── backends ──────────────────────────────────────────────────────────────


class _BackendProtocol(Protocol):
    name: str

    def poll_once(self, capsule_dir: Path, conn: sqlite3.Connection) -> int: ...

    def close(self) -> None: ...


class PollingBackend:
    """Incremental directory scan — always available, zero extra deps."""

    name = "polling"

    def poll_once(self, capsule_dir: Path, conn: sqlite3.Connection) -> int:
        from novafabric.registry.runs_cache import build_runs_index  # noqa: PLC0415
        return build_runs_index(capsule_dir, conn, incremental=True)

    def close(self) -> None:
        pass


class WatchdogBackend:
    """inotify/FSEvents/kqueue event-driven backend.

    Raises ``ImportError`` at construction time when ``watchdog`` is not
    installed (``pip install novafabric[watch]``).
    Registers exactly ONE OS-level watch on the parent capsule directory.
    """

    name = "watchdog"

    # Bound on the event queue (project rule: no unbounded queues — the
    # observer thread produces, poll_once consumes every NOVA_WATCHER_INTERVAL
    # seconds, and a mass ingest can create directories faster than the drain).
    # 4096 Path entries is far past any burst a 2 s poll window has seen, and
    # overflow DEGRADES to a full incremental rescan rather than dropping —
    # a dropped create event here would mean a capsule that silently never
    # reaches the index, which is exactly the misreport class this system
    # exists to prevent.
    QUEUE_MAX = 4096

    #: Most capsule directories kept waiting for their ``capsule.yaml``. A capture
    #: creates its directory when it starts and writes ``capsule.yaml`` only at
    #: finalize, so the create event is drained before there is a manifest to
    #: read. Such a directory is re-checked on every poll instead of dropped (it
    #: used to be dropped, and the run never reached the index). Past the bound,
    #: the overflow flag degrades to a rescan, as for the queue.
    PENDING_MAX = 4096

    def __init__(self, capsule_dir: Path) -> None:
        from watchdog.observers import Observer  # noqa: PLC0415

        self._capsule_dir = capsule_dir
        self._queue: queue.Queue[Path] = queue.Queue(maxsize=self.QUEUE_MAX)
        self._overflowed = threading.Event()
        #: Capsule directories seen without a ``capsule.yaml`` yet (see PENDING_MAX).
        self._pending: set[Path] = set()
        #: True once the full pending set refused a directory, until a sweep has
        #: re-adopted every directory still awaiting its manifest.
        self._refused = False
        self._observer = Observer()
        self._scheduled = False
        if capsule_dir.exists():
            self._schedule()

    def _schedule(self) -> None:
        from watchdog.events import (
            FileSystemEventHandler,  # noqa: PLC0415
        )

        queue_ref = self._queue
        overflow_ref = self._overflowed

        class _Handler(FileSystemEventHandler):
            def on_created(self, event: Any) -> None:
                if not event.is_directory:
                    return
                try:
                    queue_ref.put_nowait(Path(event.src_path))
                except queue.Full:
                    # Never block or raise in the observer thread. The flag
                    # makes the next poll_once run a full incremental rescan,
                    # which indexes this capsule anyway — degraded, not lost.
                    overflow_ref.set()

        self._observer.schedule(
            _Handler(), str(self._capsule_dir), recursive=False
        )
        if not self._observer.is_alive():
            self._observer.start()
        self._scheduled = True
        # A capture already running when the watch starts created its directory
        # before it, so no create event will come. Its manifest arrives later;
        # the startup index cannot read it either. Watch it like a queued one.
        # The watch is live first, so nothing falls between the two.
        self._adopt_unfinished()

    def _adopt_unfinished(self) -> None:
        """Add every capsule directory still awaiting its manifest to the pending set.

        Used at watch start, and again once the pending set has room after it
        refused a directory: a refused directory is in neither the queue nor the
        set, so without this sweep a capture still running when the set drained
        below its bound was never looked at again.
        """
        try:
            entries = list(self._capsule_dir.iterdir())
        except OSError:
            entries = []
        for entry in entries:
            if self._awaiting_manifest(entry):
                self._keep_pending(entry)

    @staticmethod
    def _awaiting_manifest(path: Path) -> bool:
        """True for a real directory (not a link) with no ``capsule.yaml`` entry yet."""
        try:
            if path.is_symlink() or not path.is_dir():
                return False
            os.lstat(path / "capsule.yaml")
        except FileNotFoundError:
            return True
        except OSError:
            return False
        return False

    def _keep_pending(self, path: Path) -> None:
        if path in self._pending:
            return
        if len(self._pending) >= self.PENDING_MAX:
            # Degrade, never drop: the rescan indexes whatever has a manifest,
            # and the sweep in poll_once re-adopts this directory once there
            # is room if it is still waiting then.
            self._refused = True
            self._overflowed.set()
            return
        self._pending.add(path)

    def poll_once(self, capsule_dir: Path, conn: sqlite3.Connection) -> int:
        if not self._scheduled and capsule_dir.exists():
            self._schedule()

        inserted = 0
        if self._overflowed.is_set():
            # The bounded queue overflowed since the last poll: events were
            # not enqueued, so the queue alone is no longer a complete record
            # of what was created. Fall back to the polling backend's
            # incremental rescan (idempotent upserts make any double-visit of
            # still-queued paths harmless), then continue draining normally.
            self._overflowed.clear()
            from novafabric.registry.runs_cache import (  # noqa: PLC0415
                build_runs_index,
            )

            logger.warning(
                "capsule watcher event queue overflowed (maxsize=%d); "
                "degrading to a full incremental rescan of %s",
                self.QUEUE_MAX,
                capsule_dir,
            )
            try:
                inserted += build_runs_index(capsule_dir, conn, incremental=True)
            except sqlite3.Error:
                self._overflowed.set()  # still to be done
                raise
        # Directories still waiting for their manifest are re-checked first.
        candidates: list[Path] = sorted(self._pending)
        self._pending.clear()
        while True:
            try:
                candidates.append(self._queue.get_nowait())
            except queue.Empty:
                break
        # One directory can be both pending and queued again; visit it once.
        todo = list(dict.fromkeys(candidates))
        for done, p in enumerate(todo):
            try:
                inserted += self._ingest_candidate(conn, p)
                conn.commit()
            except sqlite3.Error as exc:
                conn.rollback()
                logger.warning(
                    "capsule watcher: the registry did not take %s, trying again: %s",
                    p.name, exc,
                )
                for left in todo[done:]:
                    self._keep_pending(left)
                break
        if self._refused and len(self._pending) < self.PENDING_MAX:
            # Room again after a refusal. The refused directory may still be
            # running: the rescans while saturated found no manifest, and once
            # the set drains below its bound nothing else would look at it.
            # Re-adopt everything still awaiting a manifest (this may refuse
            # again, which sets the flag again).
            self._refused = False
            self._adopt_unfinished()
        if len(self._pending) >= self.PENDING_MAX:
            # Saturated: a directory refused a pending slot is in neither the
            # queue nor the set, so rescan on every poll (the polling backend's
            # behaviour) until there is room; its manifest is found when written.
            self._overflowed.set()
        return inserted

    def _ingest_candidate(self, conn: sqlite3.Connection, p: Path) -> int:
        """List and index one directory; 1 once both are written, else 0."""
        import yaml  # noqa: PLC0415

        from novafabric.query.content_index import maybe_index_capsule  # noqa: PLC0415
        from novafabric.registry.runs_cache import (  # noqa: PLC0415
            _warn_conflict,
            drop_if_capsule_gone,
            rival_holder,
            upsert_run,
        )
        from novafabric.serve.capsule_loader import load_manifest_for_index  # noqa: PLC0415

        if self._awaiting_manifest(p):
            # A capture still running: its capsule.yaml is written at
            # finalize. Look again next poll rather than lose the run.
            self._keep_pending(p)
            return 0
        # A watch event for a link (to a directory anywhere) is not a
        # capsule this server lists: iter_capsule_dirs' rule, per event.
        if p.is_symlink() or not is_capsule_regular_file(p, "capsule.yaml"):
            return 0
        try:
            m = load_manifest_for_index(p)
        except FileNotFoundError:
            if self._awaiting_manifest(p):
                self._keep_pending(p)
            return 0
        except (OSError, ValueError, RecursionError, yaml.YAMLError) as exc:
            _note_unreadable(conn, p, exc)
            return 0
        summary = _manifest_to_summary(p, m)
        run_id = summary["run_id"]
        holder = rival_holder(conn, run_id, p)
        if holder is not None:
            _warn_conflict(run_id, holder.name, p.name)
            return 0
        upsert_run(conn, summary)
        if drop_if_capsule_gone(conn, run_id, p):
            return 0
        conn.commit()  # listed, whatever becomes of its text
        # ADR-0204 (experimental): fail-open content indexing on ingest.
        if not maybe_index_capsule(conn, p, run_id):
            self._keep_pending(p)
            return 0
        return 1

    def close(self) -> None:
        if self._observer.is_alive():
            self._observer.stop()
            self._observer.join()


# ── main class ────────────────────────────────────────────────────────────


class CapsuleWatcher:
    """Manages capsule-directory indexing into runs_cache.

    Used by ``nova serve`` (background daemon) and ``nova ingest-capsule``
    (standalone CLI).
    """

    def __init__(
        self,
        capsule_dir: Path,
        db_path: Path | None = None,
        interval: float | None = None,
        backend: str | None = None,
    ) -> None:
        """*interval* / *backend* given explicitly win over the environment.

        ``None`` (the default) means "not given": ``NOVA_WATCHER_INTERVAL`` /
        ``NOVA_WATCHER_BACKEND`` apply, else ``2.0`` / ``auto``. Raises
        :class:`WatcherConfigError` for an unknown backend or a bad interval.
        """
        self._capsule_dir = capsule_dir
        self._db_path = db_path
        self.settings = resolve_watcher_settings(backend=backend, interval=interval)
        self._interval = self.settings.interval

        resolved = self.settings.backend
        if resolved == "watchdog":
            self._backend: _BackendProtocol = WatchdogBackend(capsule_dir)
        elif resolved == "polling":
            self._backend = PollingBackend()
        else:  # "auto"
            try:
                self._backend = WatchdogBackend(capsule_dir)
            except ImportError:
                self._backend = PollingBackend()

    # ── internal ──────────────────────────────────────────────────────────

    def _open_conn(self) -> sqlite3.Connection:
        from novafabric.registry.store import get_connection, init_schema  # noqa: PLC0415
        conn = get_connection(self._db_path)
        init_schema(conn)
        return conn

    # ── public API ────────────────────────────────────────────────────────

    def poll_once(self) -> int:
        """Incremental scan; returns number of new rows inserted."""
        conn = self._open_conn()
        try:
            return self._backend.poll_once(self._capsule_dir, conn)
        finally:
            conn.close()

    def ingest_one(self, run_id_or_path: str | Path) -> tuple[bool, bool]:
        """Ingest a single capsule. A path may lead anywhere the process can read.

        For a value taken from a request use :meth:`ingest_confined`.

        Returns ``(found, is_new)``:
        - ``(False, False)`` — capsule directory or capsule.yaml not found
        - ``(True, True)``  — found and newly inserted
        - ``(True, False)`` — found and existing row updated

        Raises:
            RunIdConflictError: another capsule on disk holds this run_id's row.
        """
        p = Path(run_id_or_path)
        if not p.is_absolute():
            p = self._capsule_dir / str(run_id_or_path)
            if p.is_symlink():
                # A bare name is looked up like a scan: a linked entry in the
                # capsule dir is never indexed (an explicit path may be a link).
                return False, False
        return self._index_capsule(p)

    def ingest_confined(
        self,
        run_id_or_path: str | Path,
        *,
        hold: Callable[[Path], Path] | None = None,
    ) -> tuple[bool, bool]:
        """:meth:`ingest_one` for a value taken from a request.

        A bare name is looked up in the capsule directory. A path is followed
        only if :func:`novafabric.serve.paths.confine_read` accepts it (the
        server's read roots, minus its secrets). A refused one is ``(False,
        False)``. *hold* is given the directory before anything in it is read.
        """
        confined = self._confined_capsule(run_id_or_path)
        if confined is None:
            return False, False
        if hold is not None and confined.is_dir():
            confined = hold(confined)
        return self._index_capsule(confined)

    def _confined_capsule(self, run_id_or_path: str | Path) -> Path | None:
        """The directory *run_id_or_path* names, or ``None`` if it may not be read."""
        from novafabric.serve import paths as serve_paths  # noqa: PLC0415

        text = str(run_id_or_path)
        try:
            if "/" in text or "\\" in text:
                # Relative to the capsule directory, as a bare name is.
                target = self._capsule_dir.resolve() / text
                return serve_paths.confine_read_checked(target, self._capsule_dir)
            child = self._capsule_dir / require_path_segment(text, "run_id")
            if child.is_symlink():
                return None
            return resolve_inside(self._capsule_dir, child)
        except (
            serve_paths.PathConfinementError,
            UnsafePathSegmentError,
            PathEscapeError,
        ) as exc:
            logger.warning("capsule watcher: ingest refused: %s", exc)
            return None

    def _index_capsule(self, p: Path) -> tuple[bool, bool]:
        import yaml  # noqa: PLC0415

        from novafabric.registry.runs_cache import (  # noqa: PLC0415
            RunIdConflictError,
            drop_if_capsule_gone,
            rival_holder,
            upsert_run,
        )
        from novafabric.serve.capsule_loader import load_manifest_for_index  # noqa: PLC0415

        if not p.exists() or not (p / "capsule.yaml").exists():
            return False, False
        try:
            m = load_manifest_for_index(p)
        except FileNotFoundError:
            return False, False
        except (OSError, ValueError, RecursionError, yaml.YAMLError) as exc:
            conn = self._open_conn()
            try:
                _note_unreadable(conn, p, exc)
                conn.commit()
            finally:
                conn.close()
            return False, False

        conn = self._open_conn()
        try:
            summary = _manifest_to_summary(p, m)
            run_id = summary["run_id"]
            holder = rival_holder(conn, run_id, p)
            if holder is not None:
                raise RunIdConflictError(
                    f"run_id {run_id} is already held by capsule {holder.name}; not indexed"
                )
            is_new = not bool(
                conn.execute(
                    "SELECT 1 FROM runs_cache WHERE run_id = ?", (run_id,)
                ).fetchone()
            )
            check_capsule_root_pins(operation="capsule ingest")
            upsert_run(conn, summary)
            if drop_if_capsule_gone(conn, run_id, p):
                conn.commit()
                return False, False
            # ADR-0204 (experimental): fail-open content indexing on ingest.
            from novafabric.query.content_index import maybe_index_capsule  # noqa: PLC0415
            maybe_index_capsule(conn, p, run_id)
            conn.commit()
        finally:
            conn.close()
        return True, is_new

    def ingest_all(self, *, trust_stamps: bool = False, commit_each: bool = False) -> int:
        """Full non-incremental re-index; returns the number of indexed capsules.

        Reads every manifest, unless ``trust_stamps`` lets it keep the rows of those that
        did not change (:mod:`novafabric.registry._index_stamp`). ``commit_each`` commits
        capsule by capsule, so that another writer does not wait for the whole scan.
        """
        from novafabric.registry.runs_cache import build_runs_index  # noqa: PLC0415
        conn = self._open_conn()
        try:
            return build_runs_index(
                self._capsule_dir,
                conn,
                incremental=False,
                trust_stamps=trust_stamps,
                commit_each=commit_each,
            )
        finally:
            conn.close()

    def run_forever(self) -> None:
        """Polling loop; exits cleanly on KeyboardInterrupt."""
        try:
            while True:
                try:
                    self.poll_once()
                except Exception as _exc:  # noqa: BLE001
                    logger.debug("capsule watcher: poll error: %s", _exc)
                time.sleep(self._interval)
        except KeyboardInterrupt:
            pass

    def start_background(self) -> threading.Thread:
        """Start ``run_forever()`` in a daemon thread and return it."""
        t = threading.Thread(
            target=self.run_forever, daemon=True, name="nova-capsule-watcher"
        )
        t.start()
        return t

    def backend_name(self) -> str:
        """Return ``'polling'`` or ``'watchdog'``."""
        return self._backend.name

    @property
    def interval(self) -> float:
        """The effective poll interval in seconds (flag > env > default)."""
        return self._interval

    def close(self) -> None:
        """Stop any OS-level watchers (WatchdogBackend only)."""
        self._backend.close()
