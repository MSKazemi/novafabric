"""The knowledge-graph worker process: ``python -P -m novafabric.kg.worker``.

One request per process. It opens the store once, runs one operation, closes the
connection and then the database, and only then answers. Kuzu is a native library;
running it here means a segmentation fault ends this process and not ``nova serve``.

Protocol (JSON lines). The parent writes one request to stdin and keeps it open;
closing it asks a long ingest to stop between capsules. The child writes ``log``,
``progress``, ``item`` and ``closing`` messages, then one ``result`` or ``error``.
``progress`` names the capsule whose ingest starts and ``item`` holds the outcome of one
that is done, so a death in between is that capsule's. ``closing``
holds the ``value`` of a finished write whose commits outlive a crash from there on;
the parent uses it only after a new worker has read the store. An ingest over
``batch_memory_mb`` of resident memory ends after the capsule it is at, and its
``items`` say how far it came: Kuzu frees what it holds for new edges only on close.
"""
from __future__ import annotations

import json
import logging
import os
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from typing import IO, Any

from novafabric._capsule_fs import (
    CapsuleRootChangedError,
    capsule_root_pin_scope,
    check_capsule_root_pins,
    pin_capsule_root,
)
from novafabric.compliance.export._seal_guard import seal_verdict_for_reading
from novafabric.kg.capsule_ingest import capsule_event_files, ingest_capsule_dir
from novafabric.kg.pipeline import KGIngestionPipeline
from novafabric.kg.reports import agent_report
from novafabric.kg.spkg.graph_store import SpkgGraphStore
from novafabric.kg.store import LOCKED_MESSAGE, KGStore
from novafabric.kg.worker_memory import resident_mb
from novafabric.lineage._kuzu_erase import KuzuLineageEraser
from novafabric.trust.novaseal.capsule_verify import seal_status_of

#: How long a worker whose parent closed stdin may take to finish before it exits
#: on its own, so a server that died abruptly leaves no process behind.
_ORPHAN_GRACE_S = 30.0

#: Operations that write nothing: the store is opened read-only for them.
_READ_OPS = frozenset({"status", "audit", "topology", "agent_edges"})

#: The reads of the console: the store is never opened for writing, not even to recover
#: it, and a store that cannot be opened so fails this call only.
_NEVER_WRITE_OPS = frozenset({"agent_report", "audit_report"})

#: Writes that stand if closing the store then crashes: Kuzu syncs its log at every
#: commit and replays it on the next open, and running one again changes nothing.
#: Not ``forget_run``: an erasure is reported done only after a clean close.
_KEPT_IF_CLOSE_CRASHES = frozenset({"init", "ingest", "ingest_capsule", "check_writable"})


#: The answer for a capsule that is not the directory the server named any more.
_CHANGED = "the capsule directory changed while it was read; nothing of it was ingested"


@contextmanager
def _held(target: Path, identity: list[int] | None) -> Iterator[None]:
    """Read *target* only as the directory with *identity*, ``[st_dev, st_ino]``.

    The server names the directory it resolved: this process opens it by name, and by
    then the name can mean another one.
    """
    with capsule_root_pin_scope():
        if identity is not None:
            pin_capsule_root(target, (identity[0], identity[1]))
        yield


def _ingest_dir(pipeline: KGIngestionPipeline, target: Path) -> dict[str, Any]:
    """Ingest one capsule directory, with verification read from its own seal."""
    # The seal, not a flag — and a seal that does not name the streams about to be
    # read cannot vouch for them (a stream added after sealing, or a seal made
    # before evidence digests), so it is not "valid" for this ingest.
    verdict = seal_verdict_for_reading(target, capsule_event_files(target))
    seal = seal_status_of(verdict)
    result = ingest_capsule_dir(
        pipeline, target,
        novaseal_valid=seal == "valid",
        seal_status=seal,
        operation="nova serve",
    )
    return {
        "ingested": result.ingested,
        "skipped": result.skipped + len(result.unreadable),
        "written": result.written,
        "tampered": int(result.tampered),
        "seal_reason": verdict.reason,
    }


def run_op(
    store: KGStore,
    op: str,
    args: dict[str, Any],
    *,
    progress: Callable[[str], None],
    should_stop: Callable[[], bool],
    memory_full: Callable[[], bool] = lambda: False,
    done: Callable[[dict[str, Any]], None] = lambda _item: None,
) -> Any:
    """Run one named operation on an open *store* and return its JSON-able result.

    *progress* gets the path of each capsule before its ingest and *done* the outcome.
    """
    if op == "init":
        store.init_schema()
        return None
    if op == "check_writable":
        store.check_writable()
        return None
    if op == "forget_run":
        store.init_schema()
        store.forget_run(args["keys"])
        return None
    if op == "status":
        return store.get_status()
    if op in ("audit", "audit_report"):
        return store.get_audit()
    if op == "agent_report":
        return agent_report(store, args["agent_id"], most=args["most"])
    if op == "topology":
        return store.get_topology_graph(
            max_nodes=args["max_nodes"], max_edges=args["max_edges"]
        )
    if op == "agent_edges":
        edges = agent_report(store, args["agent_id"], most=args.get("limit", 10_000))
        del edges["agent_id"]  # the route that asked adds it
        return edges
    if op == "ingest":
        store.init_schema()
        pipeline = KGIngestionPipeline(store)
        items: list[dict[str, Any]] = []
        pins = args.get("pins", {})
        for target in args["dirs"]:
            if should_stop():
                return {"items": items, "stopped": True}
            if items and memory_full():  # never before the first: each worker gets on
                break
            progress(target)
            try:
                with _held(Path(target), pins.get(target)):
                    items.append(
                        {"dir": target, "result": _ingest_dir(pipeline, Path(target))}
                    )
            except CapsuleRootChangedError:
                pipeline = KGIngestionPipeline(store)  # drops the events it had read
                items.append({"dir": target, "error": _CHANGED})
            except Exception as exc:  # noqa: BLE001 — one bad capsule, not the batch
                items.append({"dir": target, "error": str(exc)})
            done(items[-1])
        return {"items": items, "stopped": False}
    if op == "ingest_capsule":
        store.init_schema()
        pipeline = KGIngestionPipeline(store)
        target_dir = Path(args["dir"])
        try:
            with _held(target_dir, args.get("pin")):
                if not capsule_event_files(target_dir):
                    check_capsule_root_pins(operation="nova serve")
                    return {"no_events": True}
                progress(args["dir"])
                result = ingest_capsule_dir(
                    pipeline, target_dir,
                    novaseal_valid=args["novaseal_valid"],
                    seal_status=args["seal_status"],
                    operation="nova serve",
                )
        except CapsuleRootChangedError:
            return {"changed": True}
        return {
            "no_events": False,
            "ingested": result.ingested,
            "skipped": result.skipped,
            "written": result.written,
            "files": list(result.files),
            "unreadable": list(result.unreadable),
            "tampered": result.tampered,
        }
    raise ValueError(f"unknown knowledge-graph operation {op!r}")


def _json_default(value: object) -> str:
    return value.isoformat() if isinstance(value, date) else str(value)


class _Channel:
    """The parent's end of the protocol."""

    def __init__(self, stream: IO[str]) -> None:
        self._stream = stream
        self._lock = threading.Lock()

    def send(self, message: dict[str, Any]) -> None:
        line = json.dumps(message, default=_json_default)
        with self._lock:
            try:
                self._stream.write(line + "\n")
                self._stream.flush()
            except OSError:  # the parent is gone; finish and close the store anyway
                pass


class _ForwardLogs(logging.Handler):
    """Send log records to the parent, which logs them under the same logger."""

    def __init__(self, channel: _Channel) -> None:
        super().__init__(logging.INFO)
        self._channel = channel

    def emit(self, record: logging.LogRecord) -> None:
        self._channel.send({
            "type": "log",
            "logger": record.name,
            "level": record.levelno,
            "message": record.getMessage(),
        })


#: Operations on a temporary graph: built from the request's edges, never the
#: persistent store.
_GRAPH_QUERY_OPS = frozenset({"attack_path", "blast_radius"})


def run_graph_query(store: SpkgGraphStore, op: str, args: dict[str, Any]) -> Any:
    """Build the temporary graph from ``args["edges"]`` and answer one query."""
    store.ingest_edges(args["edges"])
    if op == "attack_path":
        return store.attack_path(
            args["source_id"], args["target_id"], max_depth=args["max_depth"]
        )
    walk = store.ancestors if args["upstream"] else store.descendants
    return walk(args["node_id"], args["max_depth"])


#: The one operation on a lineage file, which is not a knowledge-graph store.
_FORGET_LINEAGE_OP = "forget_lineage_runs"


def _open(op: str, path: str) -> Any:
    """The store that *op* works on."""
    if op == _FORGET_LINEAGE_OP:
        return KuzuLineageEraser(path)
    if op in _GRAPH_QUERY_OPS:
        return SpkgGraphStore(path)
    if op in _NEVER_WRITE_OPS:
        return KGStore(path, never_write=True)
    return KGStore(path, read_only=op in _READ_OPS)


def _serve(request: dict[str, Any], channel: _Channel, stop: threading.Event) -> None:
    query = request["op"] in _GRAPH_QUERY_OPS
    try:
        store = _open(request["op"], request["path"])
    except ImportError as exc:
        channel.send({"type": "error", "kind": "import", "message": str(exc)})
        return
    except Exception as exc:  # noqa: BLE001 — any open failure is reported to the parent
        kind = "busy" if LOCKED_MESSAGE in str(exc) else "open"
        if kind == "open" and request["op"] in _NEVER_WRITE_OPS:
            kind = "op"  # a writer may well open it: the graph is not paused
        channel.send({"type": "error", "kind": kind, "message": str(exc)})
        return
    closing: dict[str, Any] = {"type": "closing"}
    try:
        try:
            value = (
                store.forget_runs(request["args"]["run_ids"])
                if request["op"] == _FORGET_LINEAGE_OP
                else run_graph_query(store, request["op"], request["args"])
                if query
                else run_op(
                    store,
                    request["op"],
                    request["args"],
                    progress=lambda target: channel.send(
                        {"type": "progress", "item": Path(target).name, "dir": target}
                    ),
                    done=lambda item: channel.send({"type": "item", "item": item}),
                    should_stop=stop.is_set,
                    memory_full=lambda: (resident_mb(os.getpid()) or 0)
                    > request["batch_memory_mb"],
                )
            )
            if request["op"] in _KEPT_IF_CLOSE_CRASHES:
                closing["value"] = value
        finally:
            # A crash from here on is the store's, not the last capsule's.
            channel.send(closing)
            store.close()
    except Exception as exc:  # noqa: BLE001 — reported, never a silent exit
        channel.send({"type": "error", "kind": "op", "message": str(exc)})
        return
    channel.send({"type": "result", "value": value})


def _watch_parent(stop: threading.Event) -> None:
    """Set *stop* when the parent closes stdin (shutting down, or gone)."""
    # os.read, not sys.stdin: a daemon thread blocked in a buffered reader
    # aborts the interpreter at exit.
    while os.read(0, 4096):
        pass
    stop.set()
    time.sleep(_ORPHAN_GRACE_S)  # normally the process has exited by now
    os._exit(1)


def _keep_memory_out_of_core_dumps() -> None:
    """Let a crash end this process at once, and leave no graph content in a core file.

    Kuzu reserves 8 TiB of address space. Where core dumps are on, the kernel walks all
    of it before the process ends: minutes, in which the parent takes a crashed worker
    for a hanging one and drops a write that had finished. A core size limit of 0 is not
    enough, because the kernel ignores it for a core handler behind a pipe.
    """
    try:
        Path("/proc/self/coredump_filter").write_text("0", encoding="ascii")
    except OSError:
        pass  # not Linux, or no /proc: only the end of a crashed worker is slower


def main() -> None:
    _keep_memory_out_of_core_dumps()
    # Keep the protocol on its own descriptor: anything a library prints to
    # stdout goes to stderr instead of corrupting a reply.
    protocol = os.fdopen(os.dup(1), "w", encoding="utf-8")
    os.dup2(2, 1)
    channel = _Channel(protocol)
    root = logging.getLogger()
    root.addHandler(_ForwardLogs(channel))
    root.setLevel(logging.INFO)

    request = json.loads(sys.stdin.buffer.readline())
    stop = threading.Event()
    threading.Thread(target=_watch_parent, args=(stop,), daemon=True).start()
    _serve(request, channel, stop)


if __name__ == "__main__":
    main()
