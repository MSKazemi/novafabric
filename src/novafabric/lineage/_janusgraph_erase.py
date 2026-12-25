"""Remove purged runs from a JanusGraph lineage graph. Experimental.

The graph is the one :class:`~novafabric.lineage.backends.janusgraph.JanusGraphLineageStore`
writes: each edge names the run that recorded it in ``capsule_run_id``.
"""

from __future__ import annotations

import queue
import threading
import time
from collections.abc import Callable
from typing import Any

from novafabric.lineage.backends.janusgraph import JanusGraphLineageStore

#: Vertices named in one request: a long list would pass the server's message limit.
_CHUNK = 500


def forget_runs(endpoint: str, run_ids: list[str], *, timeout_s: float) -> set[str]:
    """Remove the edges *run_ids* recorded, then their vertices that no edge uses.

    An edge that another run recorded stays, with the vertices it uses, and so does the
    vertex of any other run. An import that runs at the same time can lose an edge: it
    looks up a vertex and adds the edge in two requests. The server
    commits each step by itself, so a failure can leave a part removed. Without an
    index each step reads the whole graph.

    Returns the runs that stay in doubt: an edge at their vertex or at one of their
    artifacts does not say which run recorded it, or an edge stays that only the run
    itself records. Raises ``TimeoutError`` after *timeout_s*; no new step then starts.
    """
    deadline = time.monotonic() + timeout_s
    answer: queue.Queue[set[str] | BaseException] = queue.Queue(1)

    def _work() -> None:
        try:
            answer.put(_forget(endpoint, run_ids, deadline))
        except BaseException as exc:  # noqa: BLE001 — raised in the caller's thread
            answer.put(exc)

    # The driver runs an event loop of its own, which a thread that already runs one
    # (a server route) refuses; and it does not bound connecting.
    threading.Thread(target=_work, name="purge-janusgraph", daemon=True).start()
    try:
        result = answer.get(timeout=timeout_s)
    except queue.Empty:
        raise TimeoutError("the graph server did not answer in time") from None
    if isinstance(result, BaseException):
        raise result
    return result


def _forget(endpoint: str, run_ids: list[str], deadline: float) -> set[str]:
    store = JanusGraphLineageStore(endpoint)
    try:
        store._connect(read_timeout=_left(deadline), write_timeout=_left(deadline))
        return _remove(store._g, run_ids, lambda: _left(deadline))
    finally:
        store.close()


def _left(deadline: float) -> float:
    left = deadline - time.monotonic()
    if left <= 0:
        raise TimeoutError("no time left for the graph server")
    return left


def _remove(source: Any, run_ids: list[str], left: Callable[[], float]) -> set[str]:
    from gremlin_python.process.graph_traversal import __ as anonymous  # noqa: PLC0415
    from gremlin_python.process.traversal import P  # noqa: PLC0415

    def _g() -> Any:
        """The traversal source, bounded on the server too by the time that is left."""
        return source.with_("evaluationTimeout", max(1, int(left() * 1000)))

    def _edges() -> Any:
        return _g().E().has("capsule_run_id", P.within(run_ids))

    def _runs() -> Any:
        return _g().V().has("run_id", P.within(run_ids))

    # toList(), not iterate(): JanusGraph 1.1 refuses the step that iterate() adds.
    ends = _edges().bothV().dedup().id_().toList()
    _edges().drop().toList()
    for start in range(0, len(ends), _CHUNK):
        (
            _g()
            .V(*ends[start : start + _CHUNK])
            .hasNot("run_id")
            .not_(anonymous.bothE())
            .drop()
            .toList()
        )
    _runs().not_(anonymous.bothE()).drop().toList()
    unnamed = (anonymous.hasNot("capsule_run_id"), anonymous.has("capsule_run_id", ""))
    # Of the edges of others, only a replay names the run: from the replay to this run.
    odd = _runs().where(
        anonymous.or_(
            anonymous.outE(),
            anonymous.inE().or_(*unnamed),
            anonymous.inE().outV().hasNot("run_id"),
        )
    )
    in_doubt = {str(run_id) for run_id in odd.values("run_id").toList()}
    refs = _g().E().or_(*unnamed).bothV().dedup().values("node_ref").toList()
    return in_doubt | {i for i in run_ids if any(r.startswith(f"artifact:{i}:") for r in refs)}
