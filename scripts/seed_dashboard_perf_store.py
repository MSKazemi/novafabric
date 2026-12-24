"""Seed an empty NovaFabric home for the dashboard performance measurement.

``ui/dashboard/tests/live/dashboard-perf.spec.ts`` runs this before it starts a real
``nova serve`` on the same home. The data is synthetic, public-safe and the same for the
same arguments (``--now`` included):

- ``--runs`` rows in the runs index (``runs_cache``), one minute apart, every fifth one
  failed. They name no capsule on disk: the Runs list, its search and the aggregates read
  the index, and 100,000 capsule directories would measure the disk instead;
- two capsules of ``--events`` recorded calls each (60 % model calls, the rest tool calls,
  under one root span), one response in 100 different, for the run detail, the trace and
  the diff; and ``SMALL_RUNS`` capsules of ``SMALL_EVENTS`` calls;
- a lineage store of ``--lineage-nodes`` nodes in disjoint pairs, as in
  ``tests/e2e/fixtures/scale.ts``: the most nodes the Lineage tab can load;
- ``--graph-nodes`` topology nodes: one capsule per run node, each calling one model, and
  every tenth one a second model, so that the clusters are linked.

It writes only below ``--home`` and refuses a home that already holds a registry database
or capsules.

    python scripts/seed_dashboard_perf_store.py --home /tmp/perf-home --runs 100000
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Iterable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import yaml

SMALL_RUNS = 20
SMALL_EVENTS = 30
#: Topology nodes per model node: about this many runs share one model (one cluster).
RUNS_PER_MODEL = 50


class HomeNotEmptyError(ValueError):
    """The target home already holds data; nothing was written."""


def _iso(at: datetime) -> str:
    return at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _row(
    run_id: str, at: datetime, *, failed: bool, models: int, tools: int, case: str, path: str | None
) -> tuple[Any, ...]:
    return (
        run_id,
        "failure" if failed else "success",
        _iso(at),
        _iso(at + timedelta(seconds=4)),
        4000.0,
        1 if failed else 0,
        models,
        tools,
        0,
        json.dumps(["python", "agent.py", f"--case={case}"]),
        "0.0.0",
        path,
    )


def _index_rows(runs: int, now: datetime) -> Iterator[tuple[Any, ...]]:
    for i in range(runs):
        yield _row(
            f"run-{i:07d}", now - timedelta(hours=1, minutes=i), failed=i % 5 == 0,
            models=3, tools=2, case=f"{i:07d}", path=None,
        )


def _calls(
    events: int, at: datetime, side: str
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    models = round(events * 0.6)

    def said(k: int, text: str) -> str:
        return f"{text} {side}" if k % 100 == 50 else text

    model_calls = [
        {
            "model_call_id": f"mc-{k}",
            "parent_span_id": "root",
            "gen_ai.system": "synthetic",
            "gen_ai.request.model": f"model-{k % 5}",
            "gen_ai.request.messages": [{"role": "user", "content": f"step {k}"}],
            "gen_ai.response.choices": [{"index": 0, "message": {"content": said(k, "answer")}}],
            "started_at": _iso(at + timedelta(seconds=2 * k)),
            "duration_ms": 800,
            "status": "success",
        }
        for k in range(models)
    ]
    tool_calls = [
        {
            "tool_call_id": f"tc-{k}",
            "parent_span_id": "root",
            "tool_name": f"tool_{k % 9}",
            "arguments": {"n": k},
            "result": said(k, "result"),
            "started_at": _iso(at + timedelta(seconds=2 * k + 1)),
            "duration_ms": 50,
            "status": "success",
        }
        for k in range(events - models)
    ]
    return model_calls, tool_calls


def _write_jsonl(path: Path, records: Iterable[dict[str, Any]]) -> None:
    path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")


def _write_capsule(
    root: Path, run_id: str, at: datetime, model_calls: list[dict[str, Any]],
    tool_calls: list[dict[str, Any]],
) -> tuple[Any, ...]:
    cap = root / run_id
    (cap / "outputs").mkdir(parents=True)
    duration_ms = 1000 * 2 * max(len(model_calls), len(tool_calls), 1)
    manifest = {
        "run_id": run_id,
        "status": "success",
        "command": ["python", "agent.py", f"--case={run_id}"],
        "created_at": _iso(at),
        "finished_at": _iso(at + timedelta(milliseconds=duration_ms)),
        "duration_ms": duration_ms,
        "exit_code": 0,
        "model_call_count": len(model_calls),
        "tool_call_count": len(tool_calls),
        "mutating_tool_count": 0,
        "novafabric_version": "0.0.0",
    }
    (cap / "capsule.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    (cap / "env.lock").write_text("python:\n  version: 3.12.3\n", encoding="utf-8")
    root_span = {
        "span_id": "root", "name": "agent", "kind": "run", "started_at": _iso(at),
        "duration_ms": duration_ms, "status": "ok",
    }
    _write_jsonl(cap / "trace.jsonl", [root_span])
    _write_jsonl(cap / "model-calls.jsonl", model_calls)
    _write_jsonl(cap / "tool-calls.jsonl", tool_calls)
    return _row(
        run_id, at, failed=False, models=len(model_calls), tools=len(tool_calls),
        case=run_id, path=str(cap.resolve()),
    )


def _detail_capsules(root: Path, events: int, now: datetime) -> Iterator[tuple[Any, ...]]:
    """The two long runs, then the short ones; newest first, above every index-only row."""
    for n, side in enumerate(("a", "b")):
        at = now - timedelta(minutes=n)
        yield _write_capsule(root, f"perf-large-{side}", at, *_calls(events, at, side))
    for n in range(SMALL_RUNS):
        at = now - timedelta(minutes=10 + n)
        yield _write_capsule(root, f"perf-small-{n:02d}", at, *_calls(SMALL_EVENTS, at, "a"))


def _graph_capsules(root: Path, nodes: int, now: datetime) -> Iterator[tuple[Any, ...]]:
    models = max(2, nodes // RUNS_PER_MODEL)
    for i in range(nodes - models):
        called = [i % models] + ([(i + 1) % models] if i % 10 == 0 else [])
        calls = [
            {
                "model_call_id": f"mc-{k}",
                "gen_ai.system": "synthetic",
                "gen_ai.request.model": f"model-{m:04d}",
                "gen_ai.response.model": f"model-{m:04d}",
                "status": "success",
            }
            for k, m in enumerate(called)
        ]
        at = now - timedelta(minutes=30, seconds=i)
        yield _write_capsule(root, f"graph-{i:06d}", at, calls, [])


def _seed_lineage(db: Path, nodes: int, now: datetime) -> int:
    from novafabric.lineage._store import LineageStore  # noqa: PLC0415
    from novafabric.lineage._types import LineageEdge, node_from_edge_dict  # noqa: PLC0415

    def asset(ref: str) -> dict[str, Any]:
        return {"kind": "asset", "registry": "local", "asset_ref": ref}

    def run(run_id: str) -> dict[str, Any]:
        return {"kind": "run", "run_id": run_id}

    edges = []
    for k in range(nodes // 2):
        source, target = (
            (run(f"run-{k:07d}"), run(f"run-{k:07d}-sub"))
            if k % 3 == 0
            else (asset(f"dataset-{k:06d}@2"), asset(f"dataset-{k:06d}@1"))
        )
        edges.append(LineageEdge(
            edge_type="spawned" if k % 3 == 0 else "derived_from",
            source=source, target=target, confidence="declared", capsule_run_id="perf-lineage",
            edge_id=f"edge-{k:06d}", created_at=_iso(now - timedelta(seconds=k)),
        ))
    with LineageStore(db) as store:
        store.replace_capsule_lineage(
            [node_from_edge_dict(end) for e in edges for end in (e.source, e.target)],
            edges, "perf-lineage",
        )
    return len(edges)


def seed(
    home: Path, *, runs: int = 0, events: int = 0, lineage_nodes: int = 0, graph_nodes: int = 0,
    now: datetime | None = None,
) -> dict[str, int]:
    """Write the store below *home* and return what was written, counted from the database."""
    from novafabric.registry.runs_cache import ensure_runs_cache  # noqa: PLC0415
    from novafabric.registry.store import get_connection, init_schema  # noqa: PLC0415

    db, capsules = home / "registry.db", home / "capsules"
    if db.exists() or (capsules.is_dir() and any(capsules.iterdir())):
        raise HomeNotEmptyError(f"{home} already holds a registry database or capsules")
    if min(runs, events, lineage_nodes, graph_nodes) < 0:
        raise ValueError("sizes must not be negative")
    at = now or datetime.now(UTC)
    capsules.mkdir(parents=True, exist_ok=True)
    conn = get_connection(db)
    try:
        init_schema(conn)
        ensure_runs_cache(conn)
        rows: list[Iterator[tuple[Any, ...]]] = [_index_rows(runs, at)]
        if events:
            rows.append(_detail_capsules(capsules, events, at))
        if graph_nodes:
            rows.append(_graph_capsules(capsules, graph_nodes, at))
        with conn:
            for batch in rows:
                conn.executemany(
                    "INSERT INTO runs_cache (run_id, status, created_at, finished_at, duration_ms,"
                    " exit_code, model_call_count, tool_call_count, mutating_tool_count,"
                    " command_json, novafabric_version, capsule_path)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    batch,
                )
        if lineage_nodes:
            _seed_lineage(db, lineage_nodes, at)
        written = {"indexed_runs": conn.execute("SELECT COUNT(*) FROM runs_cache").fetchone()[0]}
        if lineage_nodes:
            for name in ("nodes", "edges"):
                written[f"lineage_{name}"] = conn.execute(
                    f"SELECT COUNT(*) FROM lineage_{name}"  # noqa: S608 - two literal names
                ).fetchone()[0]
    finally:
        conn.close()
    written["capsules"] = sum(1 for _ in capsules.iterdir())
    return written


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--home", type=Path, required=True)
    parser.add_argument("--runs", type=int, default=0)
    parser.add_argument("--events", type=int, default=0)
    parser.add_argument("--lineage-nodes", type=int, default=0)
    parser.add_argument("--graph-nodes", type=int, default=0)
    parser.add_argument("--now", type=datetime.fromisoformat, default=None,
                        help="ISO time of the newest run (default: the current time)")
    args = parser.parse_args(argv)
    try:
        written = seed(
            args.home, runs=args.runs, events=args.events, lineage_nodes=args.lineage_nodes,
            graph_nodes=args.graph_nodes, now=args.now,
        )
    except ValueError as exc:
        sys.stderr.write(f"error: {exc}\n")
        return 2
    sys.stdout.write(json.dumps(written) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
