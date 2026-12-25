"""Measure every ``measured`` entry of ``tests/bench/slo_catalog.toml`` again, on one named machine.

Two of them are single operations at a large size: ``nova seal log verify`` on a log of
1,000,000 entries, and the comparison of two runs of 100,000 model and 100,000 tool calls.

    python scripts/measure_slo_catalog.py --list
    python scripts/measure_slo_catalog.py --out ~/slo --require-machine c7i.2xlarge \\
        --dsn postgresql://postgres:test@127.0.0.1:5432/postgres \\
        --fact region=us-west-2 --fact disk="EBS gp3, 150 GB"

Every step runs ``--repeats`` times (default 3), each time in a new process with an empty
home. The repeats are interleaved, so a slow period of the machine does not fall on one
entry alone. First a trial runs every step at a tiny size: a missing tool or a changed
interface then fails in minutes. Trial numbers are never reported.

Nothing is skipped quietly. A missing tool, a busy or unexpected machine, a changed checkout,
or a ``measured`` entry without a step stops the run before it measures (exit 2). A step that
fails, or that ``--only`` leaves out, makes the run INCOMPLETE (exit 1). Exit 0 means that
every step gave a value in every repeat; it does not mean that a value is good.

``--out`` receives ``machine.json``, ``raw/<step>-<repeat>.json`` with its ``.log``, and
``summary.json``. ``--judge summary.json`` then says for each entry whether its value may be
published, by rules that were written before the first results. The catalog is not changed: a
value goes there by hand, with its machine, its date and a workload text that is still true.

Needs Linux, ``opa`` on PATH and a Postgres server to which ``--dsn`` connects as a superuser.
Each step that uses Postgres creates a database and a role of its own and drops them; no other
database is touched. No model, cloud service or real key is used.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import http.server
import json
import math
import multiprocessing
import os
import platform
import re
import shutil
import signal
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

REPO = Path(__file__).resolve().parents[1]
CATALOG = REPO / "tests" / "bench" / "slo_catalog.toml"
PACKAGES = ("novafabric", "duckdb", "httpx", "kuzu", "networkx", "psycopg", "pyarrow", "requests")

Row = dict[str, Any]


class StepError(RuntimeError):
    """A step ran but its result cannot be used."""


def row(name: str, value: float, unit: str, **detail: Any) -> Row:
    return {"id": name, "value": value, "unit": unit, "detail": detail}


def percentile(values: Sequence[float], q: float) -> float:
    ordered = sorted(values)
    position = (len(ordered) - 1) * q
    low = math.floor(position)
    if low + 1 >= len(ordered):
        return ordered[-1]
    return ordered[low] + (position - low) * (ordered[low + 1] - ordered[low])


def straight_line(points: Sequence[tuple[float, float]]) -> tuple[float, float]:
    """``(slope, R2)`` of the least-squares line through *points*."""
    mean_x = statistics.fmean(x for x, _ in points)
    mean_y = statistics.fmean(y for _, y in points)
    spread_x = sum((x - mean_x) ** 2 for x, _ in points)
    spread_y = sum((y - mean_y) ** 2 for _, y in points)
    slope = sum((x - mean_x) * (y - mean_y) for x, y in points) / spread_x
    return slope, (slope**2 * spread_x / spread_y if spread_y else 0.0)


def timed(command: Sequence[str], env: Mapping[str, str]) -> tuple[float, str]:
    """Wall time and output of a command that must succeed: an early failure would look fast."""
    started = time.perf_counter()
    done = subprocess.run(command, env=dict(env), capture_output=True, text=True)
    seconds = time.perf_counter() - started
    if done.returncode:
        raise StepError(f"{command[:4]} exit {done.returncode}: {done.stderr[-800:]}")
    return seconds, done.stdout


def nova() -> str:
    return str(Path(sys.executable).with_name("nova"))


# --- capture.absolute-overhead.mean ---------------------------------------------------------

_WORK = """
import os, pathlib, tempfile, httpx
acc = 0
for i in range(int(os.environ["WORKLOAD_COMPUTE"])):
    acc = (acc + i * i) % 1_000_003
with tempfile.TemporaryDirectory() as td, httpx.Client(timeout=5.0) as client:
    for i in range(30):
        p = pathlib.Path(td) / f"f{i}.txt"
        p.write_text("x" * 2048)
        p.read_text()
        client.get(os.environ["WORKLOAD_URL"])
print(acc)
"""


class _Quiet(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *args: object) -> None:
        return


def _capture_sweep(millions: Sequence[int], pairs: int, *, sealed: bool) -> tuple[float, Row]:
    """Mean added seconds over the sweep; each pair is one plain and one captured run."""
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Quiet)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    points = []
    try:
        with tempfile.TemporaryDirectory(prefix="slo-capture-") as tmp:
            home = Path(tmp) / "home"
            home.mkdir()
            work = Path(tmp) / "work.py"
            work.write_text(_WORK)
            env = {
                **os.environ,
                "NOVAFABRIC_HOME": str(home),
                "WORKLOAD_URL": f"http://127.0.0.1:{server.server_port}/",
            }
            if sealed:
                timed([nova(), "seal", "init"], env)
            for size in millions:
                env["WORKLOAD_COMPUTE"] = str(size * 1_000_000)
                plain = [sys.executable, str(work)]
                timed(plain, env)  # not counted: fills the file cache
                control, added = [], []
                for i in range(pairs):
                    out = Path(tmp) / f"capsules-{size}-{i}"
                    control.append(timed(plain, env)[0])
                    captured = timed([nova(), "capture", "--output-dir", str(out), *plain], env)[0]
                    added.append(captured - control[-1])
                    found = list(out.glob("*/capsule.yaml"))
                    if len(found) != 1:
                        raise StepError(f"{len(found)} capsules in {out}, wanted 1")
                    if (found[0].parent / ".seal").exists() != sealed:
                        raise StepError(f"the capsule should {'' if sealed else 'not '}be sealed")
                    shutil.rmtree(out)
                points.append({
                    "millions": size,
                    "control_mean_s": statistics.fmean(control),
                    "added_mean_s": statistics.fmean(added),
                    "added_s": added,
                })
                print(f"{size}M sealed={sealed}: +{points[-1]['added_mean_s']:.3f} s", flush=True)
    finally:
        server.shutdown()
    return statistics.fmean(p["added_mean_s"] for p in points), {
        "sealed": sealed, "pairs_per_point": pairs, "points": points,
    }


def capture(trial: bool) -> list[Row]:
    sizes, pairs = ([1, 2], 1) if trial else ([3, 10, 30, 45, 100, 200, 400], 10)
    mean, detail = _capture_sweep(sizes, pairs, sealed=False)
    return [row("capture.absolute-overhead.mean", mean, "s", order="ascending", **detail)]


def capture_controls(trial: bool) -> list[Row]:
    """The same sweep in the other order, and the cost of sealing with keys on this machine."""
    sizes, pairs = ([2, 1], 1) if trial else ([400, 200, 100, 45, 30, 10, 3], 10)
    down, down_detail = _capture_sweep(sizes, pairs, sealed=False)
    small = sizes[::-1][:3]
    sealed, sealed_detail = _capture_sweep(small, pairs, sealed=True)
    name = "capture.absolute-overhead.mean"
    return [
        row(f"{name}/descending", down, "s", **down_detail),
        row(f"{name}/sealed-local-keys", sealed, "s", timestamp_authority=None, **sealed_detail),
    ]


# --- query.persistent-index.speedup ---------------------------------------------------------


def query(trial: bool) -> list[Row]:
    from novafabric.query import build_plan, run_query

    plan = build_plan(select="count()", group_by="model", since="3650d")
    now = dt.datetime(2026, 8, 1, tzinfo=dt.UTC)
    sizes = []
    for runs in (50, 100) if trial else (2_000, 10_000):
        with tempfile.TemporaryDirectory(prefix="slo-query-") as tmp:
            os.environ["NOVAFABRIC_HOME"] = str(Path(tmp) / "home")
            root = Path(tmp) / "capsules"
            for i in range(runs):
                run = root / f"run-{i:06d}"
                run.mkdir(parents=True)
                (run / "capsule.json").write_text(json.dumps({
                    "schema_version": "0.1.0", "run_id": run.name, "status": "success",
                    "created_at": f"2026-07-{i % 28 + 1:02d}T12:00:00Z",
                }))
                (run / "model-calls.jsonl").write_text(json.dumps({
                    "gen_ai.request.model": f"m{i % 4}", "gen_ai.response.model": f"m{i % 4}",
                    "duration_ms": 300 + i % 2000, "gen_ai.usage.input_tokens": 100 + i % 500,
                    "gen_ai.usage.output_tokens": 50 + i % 250,
                }) + "\n")

            def ask(cached: bool) -> tuple[float, list[Any]]:
                started = time.perf_counter()
                answer = run_query(plan, root, now=now, use_cache=cached)  # noqa: B023
                return time.perf_counter() - started, answer["rows"]

            _, wanted = ask(True)  # fills the index
            counted = sum(v for r in wanted for v in r.values() if isinstance(v, int))
            if counted != runs:
                raise StepError(f"the query counted {counted} of {runs} runs: {wanted[:3]}")
            scans, indexed = [], []
            for _ in range(7):
                for into, cached in ((scans, False), (indexed, True)):
                    seconds, rows = ask(cached)
                    if rows != wanted:
                        raise StepError("the index and the full scan give different rows")
                    into.append(seconds)
            sizes.append({
                "runs": runs, "full_scan_s": scans, "index_s": indexed,
                "speedup": statistics.median(scans) / statistics.median(indexed),
            })
            print(f"{runs} runs: {sizes[-1]['speedup']:.2f}x", flush=True)
    name = "query.persistent-index.speedup"
    return [
        row(name, sizes[0]["speedup"], "x", **sizes[0]),
        row(f"{name}/10k-runs", sizes[1]["speedup"], "x", **sizes[1]),
    ]


# --- topology.recluster.per-node, topology.cluster-load.p99 ---------------------------------


def _topology_size(nodes: int, passes: int) -> Row:
    from novafabric.serve.topology.cluster_store import ClusterStore
    from novafabric.serve.topology.delta_buffer import DeltaBuffer
    from novafabric.serve.topology.topology_extractor import TopologyExtractor

    with tempfile.TemporaryDirectory(prefix="slo-topology-") as tmp:
        store = ClusterStore(db_path=Path(tmp) / "clusters.duckdb")
        extractor = TopologyExtractor(store, DeltaBuffer(), louvain_resolution=1.0)
        # Passes are timed below, not run for every 10 % of growth while the graph is built.
        extractor._schedule_louvain = lambda: None  # type: ignore[method-assign]
        for i in range(nodes):
            extractor.add_agent(f"a-{i}", agent_type="llm", status="idle")
        for i in range(nodes):  # groups of 50: a ring and a hub, joined in a line
            following, hub = (i + 1) % nodes, i // 50 * 50
            if i // 50 == following // 50:
                extractor.add_edge(f"a-{i}", f"a-{following}")
            if hub != i:
                extractor.add_edge(f"a-{i}", f"a-{hub}")
        for first in range(0, nodes - 50, 50):
            extractor.add_edge(f"a-{first}", f"a-{first + 50}")
        took = []
        for _ in range(passes):
            started = time.perf_counter()
            asyncio.run(extractor.run_louvain_pass())
            took.append(time.perf_counter() - started)
            if extractor.problem is not None:  # it logs a failure and returns early: that is fast
                raise StepError(f"{nodes} nodes: the {extractor.problem} pass failed")
        seconds = statistics.median(took)
        loads, payload = [], b""
        for _ in range(20):
            started = time.perf_counter()
            payload = store.fetch_cluster_layer_arrow()
            loads.append(time.perf_counter() - started)
        if len(payload) < 200:
            raise StepError(f"{nodes} nodes: the cluster layer is empty")
    print(f"{nodes} nodes: {seconds:.2f} s", flush=True)
    return {"nodes": nodes, "recluster_s": seconds, "passes_s": took, "loads_s": loads,
            "payload_bytes": len(payload)}


def topology(trial: bool) -> list[Row]:
    sizes = [100, 200, 300] if trial else [100, 500, 1000, 2000, 4000]
    _topology_size(sizes[0], 1)  # not counted: the first pass of a process also loads libraries
    points = [_topology_size(nodes, 2 if trial else 5) for nodes in sizes]
    slope, r2 = straight_line([(p["nodes"], p["recluster_s"]) for p in points])
    worst = max(percentile(p["loads_s"], 0.99) for p in points)
    return [
        row("topology.recluster.per-node", slope, "s/node", r2=r2, points=points),
        row("topology.cluster-load.p99", worst, "s", loads_per_size=20, sizes=sizes),
    ]


# --- policy.decision.p99 --------------------------------------------------------------------


def policy(trial: bool) -> list[Row]:
    from novafabric.policy import OpaEngine, PolicyInput, PolicyResource, PolicySubject

    def ask(action: str, user: str, role: str, **resource: Any) -> PolicyInput:
        return PolicyInput(
            action=action,
            subject=PolicySubject(user=user, roles=[role]),
            resource=PolicyResource(**resource),
        )

    # asset_type is needed: without it the promote policy does not look at the score.
    agent = {"kind": "asset", "ref": "a@v1", "asset_type": "agent", "unsafe_skips": 0}
    replay = {"kind": "replay", "ref": "cap-1"}
    questions = {
        "promote-allow": (ask("promote", "alice", "engineer", **agent, eval_score=0.95), True),
        "promote-deny": (ask("promote", "alice", "engineer", **agent, eval_score=0.50), False),
        "replay-mutating-allow": (ask("replay_mutating", "root", "admin", **replay), True),
        "replay-mutating-deny": (ask("replay_mutating", "joe", "viewer", **replay), False),
    }
    engine, detail = OpaEngine(), {}
    for label, (question, allow) in questions.items():
        took = []
        for i in range(10 if trial else 505):
            started = time.perf_counter()
            answer = engine.evaluate(question)
            seconds = time.perf_counter() - started
            # The engine answers "deny" when opa itself fails; that is no decision.
            if answer.allow != allow or "opa " in (answer.reason or ""):
                raise StepError(f"{label}: wrong decision: {answer}")
            if i >= 5:
                took.append(seconds)
        detail[label] = {
            "p50_s": percentile(took, 0.5), "p99_s": percentile(took, 0.99), "all_s": took,
        }
        print(f"{label}: p99 {detail[label]['p99_s'] * 1000:.1f} ms", flush=True)
    worst = max(d["p99_s"] for d in detail.values())
    return [row("policy.decision.p99", worst, "s", policies=detail)]


# --- lineage.bulk-copy.throughput -----------------------------------------------------------


def bulk_copy(trial: bool) -> list[Row]:
    import kuzu

    from novafabric.lineage.consumer import LineageConsumer

    total = 4_000 if trial else 200_000
    edges = [
        {"src": f"run-{i}", "dst": f"artifact-{i}", "edge_type": "PRODUCED",
         "source_event_id": f"evt-{i}"}
        for i in range(total)
    ]
    consumer = LineageConsumer(nats_url="nats://unused:4222")
    rows = []
    # 500 is the batch of the first measurement; `nova lineage consume` flushes 2,000 by default.
    for batch, suffix in ((500, ""), (2_000, "/batch-2000")):
        with tempfile.TemporaryDirectory(prefix="slo-bulk-") as tmp:
            conn = kuzu.Connection(kuzu.Database(str(Path(tmp) / "db")))
            started = time.perf_counter()
            sent = sum(
                consumer.bulk_insert_edges(edges[i : i + batch], conn)
                for i in range(0, total, batch)
            )
            seconds = time.perf_counter() - started
            stored = conn.execute("MATCH ()-[e:LineageEdge]->() RETURN count(e)").get_next()[0]
        if sent != total or stored != total:
            raise StepError(f"{total} edges: {sent} reported, {stored} stored")
        rows.append(row(f"lineage.bulk-copy.throughput{suffix}", total / seconds, "edges/s",
                        edges=total, batch=batch, seconds=seconds))
        print(f"batch {batch}: {total / seconds:.0f} edges/s", flush=True)
    return rows


# --- Postgres steps -------------------------------------------------------------------------


@contextmanager
def scratch_database() -> Iterator[str]:
    """The DSN of a new database on the server of ``SLO_DSN``; it is dropped at the end."""
    import psycopg

    server = os.environ["SLO_DSN"]
    name = f"slo_measure_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(server, autocommit=True) as conn:
        conn.execute(f"CREATE DATABASE {name}")
    try:
        yield urlunsplit(urlsplit(server)._replace(path=f"/{name}"))
    finally:
        with psycopg.connect(server, autocommit=True) as conn:
            conn.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")


_RLS_NEWEST = "SELECT run_id, started_at, status FROM slo_runs {} ORDER BY started_at DESC LIMIT 50"


def _rls_client(
    dsn: str, role: str | None, tenants: Sequence[str], want: int, start: Any, results: Any,
) -> None:
    """One client process: puts its query times on *results*, or the text of its failure."""
    import psycopg

    try:
        took = []
        # Both sides send one text again and again, so the driver prepares both in the same way.
        sql = _RLS_NEWEST.format("" if role else "WHERE tenant_id = %s::uuid")
        with psycopg.connect(dsn) as conn:
            if role:
                conn.execute(f"SET ROLE {role}")
                conn.commit()  # else this side runs savepoints and the other real transactions
            start.wait(timeout=120)
            for i in range(200):
                tenant = tenants[i * 7919 % len(tenants)]
                started = time.perf_counter()
                with conn.transaction():
                    conn.execute(f"SET LOCAL app.current_tenant_id = '{tenant}'")
                    rows = conn.execute(sql, None if role else (tenant,)).fetchall()
                took.append(time.perf_counter() - started)
                if len(rows) != want:
                    raise StepError(f"{len(rows)} rows for one tenant, wanted {want}")
        results.put(took)
    except Exception as exc:  # reported by the process that started this one
        start.abort()
        results.put(repr(exc))


def _rls_p50(dsn: str, role: str | None, tenants: Sequence[str], want: int, clients: int) -> float:
    """Clients are processes: threads of one Python process queue for it, which hides the cost."""
    context = multiprocessing.get_context("spawn")
    start, results = context.Barrier(clients), context.Queue()
    children = [
        context.Process(target=_rls_client, args=(dsn, role, tenants, want, start, results),
                        daemon=True)
        for _ in range(clients)
    ]
    for child in children:
        child.start()
    answers = [results.get(timeout=900) for _ in children]
    for child in children:
        child.join()
    errors = [answer for answer in answers if isinstance(answer, str)]
    if errors:
        raise StepError(f"{len(errors)} client(s) failed: {errors}")
    return percentile([s for one in answers for s in one], 0.5)


def _rls_table(dsn: str, role: str, tenants: Sequence[str], each: int) -> None:
    import psycopg

    mine = "tenant_id = current_setting('app.current_tenant_id')::uuid"
    with psycopg.connect(dsn, autocommit=True) as conn:
        for sql in (
            "DROP TABLE IF EXISTS slo_runs",
            "CREATE TABLE slo_runs (run_id UUID, tenant_id UUID, started_at TIMESTAMPTZ, "
            "status TEXT DEFAULT 'completed', PRIMARY KEY (run_id, tenant_id))",
            "CREATE INDEX ON slo_runs (tenant_id)",
            "CREATE INDEX ON slo_runs (started_at DESC)",
            "ALTER TABLE slo_runs ENABLE ROW LEVEL SECURITY",
            "ALTER TABLE slo_runs FORCE ROW LEVEL SECURITY",
            f"CREATE POLICY tenant_isolation ON slo_runs USING ({mine}) WITH CHECK ({mine})",
            f"GRANT SELECT ON slo_runs TO {role}",
        ):
            conn.execute(sql)
        for tenant in tenants:
            conn.execute(
                "INSERT INTO slo_runs (run_id, tenant_id, started_at) SELECT gen_random_uuid(), "
                "%s::uuid, now() - random() * INTERVAL '365 days' FROM generate_series(1, %s)",
                (tenant, each),
            )
        conn.execute("VACUUM (ANALYZE) slo_runs")
    with psycopg.connect(dsn) as conn:  # the policy must hold, or its cost means nothing
        conn.execute(f"SET ROLE {role}")
        conn.commit()
        seen = []
        for tenant in (tenants[0], str(uuid.UUID(int=0))):
            with conn.transaction():
                conn.execute(f"SET LOCAL app.current_tenant_id = '{tenant}'")
                seen.append(conn.execute("SELECT count(*) FROM slo_runs").fetchone()[0])
    if seen != [each, 0]:
        raise StepError(f"tenant isolation: saw {seen} rows, wanted {[each, 0]}")


def rls(trial: bool) -> list[Row]:
    import psycopg

    clients = (1, 4) if trial else (1, 4, 8, 16, 32)
    sizes = [(2_000, 20)] if trial else [(100_000, 1000), (1_000_000, 5000)]
    role, tables = f"slo_app_{uuid.uuid4().hex[:12]}", []
    with psycopg.connect(os.environ["SLO_DSN"], autocommit=True) as server:
        server.execute(f"CREATE ROLE {role} NOLOGIN NOBYPASSRLS")
        try:
            with scratch_database() as dsn:
                for rows, count in sizes:
                    tenants, each = [str(uuid.uuid4()) for _ in range(count)], rows // count
                    _rls_table(dsn, role, tenants, each)
                    levels = []
                    for side in (None, role):  # not counted: the side that runs first reads disk
                        _rls_p50(dsn, side, tenants, min(50, each), 1)
                    for n in clients:
                        free = _rls_p50(dsn, None, tenants, min(50, each), n)
                        held = _rls_p50(dsn, role, tenants, min(50, each), n)
                        levels.append({"clients": n, "without_p50_s": free, "with_p50_s": held,
                                       "added_percent": (held / free - 1) * 100})
                        print(f"{rows} rows, {n} clients: {levels[-1]['added_percent']:+.1f} %",
                              flush=True)
                    tables.append({"rows": rows, "tenants": count, "levels": levels})
        finally:
            server.execute(f"DROP ROLE IF EXISTS {role}")
    many = [v["added_percent"] for t in tables for v in t["levels"] if v["clients"] >= 4]
    one = [v["added_percent"] for t in tables for v in t["levels"] if v["clients"] == 1]
    return [
        row("metadata.rls-overhead.p50", max(many), "%", tables=tables),
        row("metadata.rls-overhead.p50/1-client", max(one), "%"),
    ]


# --- seal.log-verify.1m-entries -------------------------------------------------------------


def _fill_sqlite(path: Path, entries: Sequence[str]) -> None:
    """The log that appending *entries* one by one leaves, without its quadratic time."""
    from novafabric.trust.novaseal.merkle import MerkleLog

    log = MerkleLog(path, root_version=2)  # the product creates its tables and triggers
    try:
        leaves, heads = _log_rows(entries)
        with log._conn as conn:
            conn.executemany(
                "INSERT INTO leaves (leaf_index, leaf_hash, entry_json) VALUES (?, ?, ?)",
                leaves[:-1])
            conn.executemany(
                "INSERT INTO tree_heads (tree_size, root_hash, root_version) VALUES (?, ?, ?)",
                heads[:-1])
        _append_last(log, entries, leaves, heads)
    finally:
        log.close()


def _fill_postgres(dsn: str, entries: Sequence[str]) -> None:
    """As :func:`_fill_sqlite`. A real append does not use the leaf sequence, so nor does this."""
    import psycopg

    from novafabric.trust.novaseal.merkle import PostgresMerkleLog

    log = PostgresMerkleLog(dsn, root_version=2)
    try:
        # The log connects, and creates its tables and triggers, only when it is first used.
        if log.root_version != 2:
            raise StepError(f"the new log has root version {log.root_version}")
        leaves, heads = _log_rows(entries)
        with psycopg.connect(dsn) as conn, conn.cursor() as cur:
            for target, rows in (
                ("nova_seal_leaves (leaf_index, leaf_hash, entry_json)", leaves),
                ("nova_seal_tree_heads (tree_size, root_hash, root_version)", heads),
            ):
                with cur.copy(f"COPY {target} FROM STDIN") as copy:
                    for one in rows[:-1]:
                        copy.write_row(one)
        _append_last(log, entries, leaves, heads)
    finally:
        log.close()
    with psycopg.connect(dsn, autocommit=True) as conn:  # else autovacuum runs meanwhile
        conn.execute("VACUUM (ANALYZE) nova_seal_leaves, nova_seal_tree_heads")


def _log_rows(entries: Sequence[str]) -> tuple[list[Any], list[Any]]:
    """The leaves of *entries* and a head for every size, hashed by the product's own code."""
    from novafabric.trust.novaseal.merkle import _leaf_hash, _prefix_roots

    hashes = [_leaf_hash(entry.encode()) for entry in entries]
    leaves = list(zip(range(len(entries)), hashes, entries, strict=True))
    return leaves, [(n, root, 2) for n, root in enumerate(_prefix_roots(hashes, 2), start=1)]


def _append_last(log: Any, entries: Sequence[str], leaves: list[Any], heads: list[Any]) -> None:
    """A real append must accept the loaded rows and continue them with the expected leaf."""
    got = log.append(json.loads(entries[-1]))
    found = [got[key] for key in ("leaf_index", "leaf_hash", "tree_size", "root_hash")]
    if found != [*leaves[-1][:2], *heads[-1][:2]]:
        raise StepError(f"the loaded log is not one that appends leave: {found}")


def _change_sqlite(path: Path, leaf: int) -> None:
    conn = sqlite3.connect(path)
    try:
        trigger = conn.execute(
            "SELECT sql FROM sqlite_master WHERE name = 'reject_leaf_update'").fetchone()[0]
        conn.execute("DROP TRIGGER reject_leaf_update")
        conn.execute("UPDATE leaves SET leaf_hash = ? WHERE leaf_index = ?", ("0" * 64, leaf))
        conn.execute(trigger)
        conn.commit()
    finally:
        conn.close()


def _change_postgres(dsn: str, leaf: int) -> None:
    import psycopg

    with psycopg.connect(dsn) as conn:
        conn.execute("SET LOCAL session_replication_role = replica")  # no trigger fires
        conn.execute(
            "UPDATE nova_seal_leaves SET leaf_hash = %s WHERE leaf_index = %s", ("0" * 64, leaf))


def seal_log_verify(trial: bool) -> list[Row]:
    """The whole command, process start included, on a log that holds a head for every size.

    After the timed runs one leaf is changed, and the same command must then fail: a check that
    passes on any log would be fast and worth nothing.
    """
    total = 1_000 if trial else 1_000_000
    entries = [json.dumps({"i": i}, separators=(",", ":")) for i in range(total)]
    rows = []

    def measure(backend: str, location: str, change: Callable[[], None]) -> None:
        env = {**os.environ, "NOVAFABRIC_SEAL_DB_PATH": location, "COLUMNS": "400"}
        command, took = [nova(), "seal", "log", "verify"], []
        for _ in range(1 if trial else 3):
            seconds, output = timed(command, env)
            text = " ".join(output.split())
            if f"backend: {backend}]" not in text or f"Leaves: {total} " not in text:
                raise StepError(f"not a check of {total} {backend} entries: {output[-600:]}")
            took.append(seconds)
        change()
        bad = subprocess.run(command, env=env, capture_output=True, text=True)
        said = " ".join((bad.stdout + bad.stderr).split())
        print(f"{backend}, one leaf changed: exit {bad.returncode}: {said[-400:]}", flush=True)
        if bad.returncode != 1 or f"backend: {backend}]" not in said:
            raise StepError(f"{backend}: a changed leaf was not reported: {said[-400:]}")
        rows.append(row(f"seal.log-verify.1m-entries.{backend}", max(took), "s",
                        entries=total, root_version=2, all_s=took))
        print(f"{backend}: slowest {max(took):.2f} s", flush=True)

    with tempfile.TemporaryDirectory(prefix="slo-seal-") as tmp:
        path = Path(tmp) / "merkle.db"
        _fill_sqlite(path, entries)
        measure("sqlite", str(path), lambda: _change_sqlite(path, total // 2))
    with scratch_database() as dsn:
        _fill_postgres(dsn, entries)
        measure("postgres", dsn, lambda: _change_postgres(dsn, total // 2))
    return rows


# --- steps that run an existing bench script ------------------------------------------------


def hot_path(trial: bool) -> list[Row]:
    calls, points = (20 if trial else 300), []
    for latency in (10, 50, 100):
        done = subprocess.run(
            [sys.executable, str(REPO / "benchmarks" / "spk_col2_hotpath.py"), "--n", str(calls),
             "--warmup", str(calls // 10), "--latency-ms", str(latency)],
            capture_output=True, text=True,
        )
        print(done.stdout, flush=True)
        # Its exit code 1 is a budget in percent, not a failure to run: the output decides.
        found = re.search(
            r"overhead \(median\): ([+-][\d.]+) ms \(([+-][\d.]+) % of a ([\d.]+) ms", done.stdout)
        events = re.search(r"captured events written: (\d+)", done.stdout)
        if done.returncode not in (0, 1) or not found or not events or int(events[1]) < calls:
            raise StepError(f"{latency} ms: exit {done.returncode}, no result for {calls} recorded "
                            f"calls: {(done.stdout + done.stderr)[-600:]}")
        points.append({"call_ms": float(found[3]), "added_ms": float(found[1]),
                       "added_percent": float(found[2]), "events": int(events[1])})
    worst = max(p["added_ms"] for p in points) / 1000
    return [row("collector.marginal-per-event", worst, "s", calls=calls, points=points)]


def diff(trial: bool) -> list[Row]:
    calls, rows = (200 if trial else 100_000), []
    # churn-drop is the slow shape: no equal arguments, and one tool call missing from run B.
    for shape, suffix in (("churn-drop", ""), ("sparse", "/sparse")):
        _, output = timed(
            [sys.executable, str(REPO / "scripts" / "bench_diff_scale.py"), "--calls", str(calls),
             "--shape", shape, "--engine-only"], os.environ)
        got = json.loads(output.strip().splitlines()[-1])
        if got["calls_per_stream"] != calls or got["model_call_pairs"] < calls:
            raise StepError(f"{shape}: not a comparison of {calls} calls: {got}")
        rows.append(row(f"diff.engine.100k-calls{suffix}", got["engine_seconds"], "s", **got))
        print(output, flush=True)
    return rows


# --- the plan -------------------------------------------------------------------------------


@dataclass(frozen=True)
class Step:
    run: Callable[[bool], list[Row]]
    #: Each value the step must give: id -> how its repeats become one value.
    gives: Mapping[str, str]
    limit_s: int
    once: bool = False


_CAPTURE = "capture.absolute-overhead.mean"
STEPS: dict[str, Step] = {
    "query": Step(query, {"query.persistent-index.speedup": "median",
                          "query.persistent-index.speedup/10k-runs": "median"}, 1200),
    "topology": Step(topology, {"topology.recluster.per-node": "mean",
                                "topology.cluster-load.p99": "max"}, 3600),
    "policy": Step(policy, {"policy.decision.p99": "max"}, 900),
    "bulk-copy": Step(bulk_copy, {"lineage.bulk-copy.throughput": "median",
                                  "lineage.bulk-copy.throughput/batch-2000": "median"}, 1800),
    "rls": Step(rls, {"metadata.rls-overhead.p50": "max",
                      "metadata.rls-overhead.p50/1-client": "max"}, 1800),
    "hot-path": Step(hot_path, {"collector.marginal-per-event": "max"}, 900),
    "seal-log-verify": Step(seal_log_verify, {"seal.log-verify.1m-entries.sqlite": "max",
                                              "seal.log-verify.1m-entries.postgres": "max"}, 1800),
    "diff": Step(diff, {"diff.engine.100k-calls": "max",
                        "diff.engine.100k-calls/sparse": "max"}, 900),
    "capture": Step(capture, {_CAPTURE: "mean"}, 5400),
    "capture-controls": Step(capture_controls, {f"{_CAPTURE}/descending": "mean",
                                                f"{_CAPTURE}/sealed-local-keys": "mean"},
                             5400, once=True),
}
STATISTICS: dict[str, Callable[[list[float]], float]] = {
    "mean": statistics.fmean, "median": statistics.median, "max": max,
}


def measured_entries() -> dict[str, dict[str, Any]]:
    entries = tomllib.loads(CATALOG.read_text(encoding="utf-8"))["entry"]
    return {e["id"]: e for e in entries if e["status"] == "measured"}


def entries_without_a_step() -> list[str]:
    given = {name for step in STEPS.values() for name in step.gives}
    return sorted(set(measured_entries()) - given)


def _output(*command: str) -> str:
    done = subprocess.run(command, capture_output=True, text=True, cwd=REPO)
    if done.returncode:
        raise StepError(f"{' '.join(command)}: {done.stderr.strip()[-300:]}")
    return done.stdout.strip()


def _first_match(path: str, pattern: str) -> str:
    try:
        found = re.search(pattern, Path(path).read_text(), re.MULTILINE)
    except OSError:
        return "unknown"
    return found[1].strip() if found else "unknown"


def machine_facts(declared: Mapping[str, str], out: Path) -> dict[str, Any]:
    packages = {}
    for name in PACKAGES:
        try:
            packages[name] = version(name)
        except PackageNotFoundError:
            packages[name] = "missing"
    memory_kb = _first_match("/proc/meminfo", r"^MemTotal:\s+(\d+)")
    return {
        "machine": _first_match("/sys/devices/virtual/dmi/id/product_name", r"^(.*)$"),
        "vendor": _first_match("/sys/devices/virtual/dmi/id/sys_vendor", r"^(.*)$"),
        "cpu_model": _first_match("/proc/cpuinfo", r"^model name\s*:\s*(.*)$"),
        "cpus": os.cpu_count(),
        "memory_gib": round(int(memory_kb) / 1024**2, 1) if memory_kb.isdigit() else memory_kb,
        "filesystem": _output("findmnt", "-no", "SOURCE,FSTYPE", "--target", str(out)),
        "disks": _output("lsblk", "-dno", "NAME,SIZE,ROTA,MODEL").splitlines(),
        "kernel": platform.release(),
        "os": _first_match("/etc/os-release", r'^PRETTY_NAME="?([^"\n]*)'),
        "python": platform.python_version(),
        "packages": packages,
        "commit": _output("git", "rev-parse", "HEAD"),
        "declared": dict(declared),
        "started_at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
    }


def problems_before_start(steps: Sequence[str], dsn: str | None) -> list[str]:
    """Everything that would make a step fail or measure the wrong code."""
    import novafabric

    found = [f"no step measures the catalog entry {name}" for name in entries_without_a_step()]
    source = Path(novafabric.__file__).resolve()
    if not source.is_relative_to(REPO / "src"):
        found.append(f"novafabric is imported from {source}, not from this checkout")
    if _output("git", "status", "--porcelain", "--untracked-files=no"):
        found.append("the checkout has changes, so its commit would not name the measured code")
    if not Path(nova()).is_file():
        found.append(f"no nova command beside {sys.executable}")
    if "policy" in steps and not shutil.which("opa"):
        found.append("opa is not on PATH (deploy/docker/Dockerfile pins the version)")
    if {"rls", "seal-log-verify"} & set(steps):
        if not dsn:
            found.append("--dsn is needed: a Postgres server for rls and seal-log-verify")
        else:
            import psycopg

            try:
                with psycopg.connect(dsn, connect_timeout=10) as conn:
                    if conn.execute("SHOW is_superuser").fetchone()[0] != "on":
                        found.append("--dsn does not connect as a superuser")
            except psycopg.Error as exc:
                found.append(f"Postgres does not answer: {exc}")
    return found


def tool_versions(steps: Sequence[str], dsn: str | None) -> dict[str, str]:
    versions = {}
    if "policy" in steps:
        versions["opa"] = _output("opa", "version").splitlines()[0]
    if dsn:
        import psycopg

        with psycopg.connect(dsn) as conn:
            versions["postgres"] = conn.execute("SHOW server_version").fetchone()[0]
    return versions


def wait_until_quiet(limit_s: int = 600) -> float:
    """Other work on the machine would be measured too, so wait for it to end, or refuse."""
    allowed = max(1.0, 0.15 * (os.cpu_count() or 1))
    deadline = time.monotonic() + limit_s
    while (load := os.getloadavg()[0]) > allowed:
        if time.monotonic() > deadline:
            raise StepError(f"the machine is busy: load {load:.1f}, allowed {allowed:.1f}")
        time.sleep(5)
    return load


def run_step(name: str, trial: bool, dsn: str | None, stem: Path) -> str | None:
    """Run one step in a new process with an empty home. The result: None, or what went wrong."""
    result, log = stem.with_suffix(".json"), stem.with_suffix(".log")
    limit = 900 if trial else STEPS[name].limit_s
    with tempfile.TemporaryDirectory(prefix="slo-home-", dir=stem.parent) as home:
        tmp = Path(home) / "tmp"
        tmp.mkdir()
        env = {
            "PATH": f"{Path(sys.executable).parent}{os.pathsep}{os.environ.get('PATH', '')}",
            "HOME": home, "TMPDIR": str(tmp), "LANG": "C.UTF-8",
            "NOVAFABRIC_HOME": f"{home}/nova", "NOVAFABRIC_SUGGEST": "0",
            "XDG_CONFIG_HOME": f"{home}/config", "XDG_DATA_HOME": f"{home}/data",
            "XDG_STATE_HOME": f"{home}/state", "XDG_CACHE_HOME": f"{home}/cache",
            **({"SLO_DSN": dsn} if dsn else {}),
        }
        command = [sys.executable, str(Path(__file__).resolve()), "--child", name,
                   "--out", str(result), *(["--trial-only"] if trial else [])]
        with log.open("w") as output:
            child = subprocess.Popen(command, env=env, cwd=REPO, stdout=output,
                                     stderr=subprocess.STDOUT, start_new_session=True)
            try:
                code = child.wait(timeout=limit)
            except subprocess.TimeoutExpired:
                return f"no result within {limit} s"
            finally:
                try:  # also what the step started and left behind
                    os.killpg(child.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                child.wait()
    if code:
        return f"exit {code}: {' | '.join(log.read_text().strip().splitlines()[-3:])[-600:]}"
    given = {r["id"] for r in json.loads(result.read_text())["rows"]}
    if given != set(STEPS[name].gives):
        return f"gave {sorted(given)}, not {sorted(STEPS[name].gives)}"
    return None


def summarize(raw: Path, repeats: int) -> tuple[dict[str, Any], list[str]]:
    """One value per id from the raw files, and every value that is missing."""
    catalog, values, missing = measured_entries(), {}, []
    for name, step in STEPS.items():
        wanted = 1 if step.once else repeats
        rows: dict[str, list[Row]] = {given: [] for given in step.gives}
        for n in range(1, wanted + 1):
            path = raw / f"{name}-{n}.json"
            for one in json.loads(path.read_text())["rows"] if path.is_file() else []:
                rows[one["id"]].append(one)
        for given, statistic in step.gives.items():
            got = [one["value"] for one in rows[given]]
            if len(got) != wanted:
                missing.append(f"{given}: {len(got)} of {wanted} repeats")
            if not got:
                continue
            values[given] = {
                "value": STATISTICS[statistic](got), "unit": rows[given][0]["unit"],
                "statistic": statistic, "repeats": got, "in_catalog": given in catalog,
            }
            if given in catalog:
                entry = catalog[given]
                if entry["unit"] != values[given]["unit"]:
                    missing.append(f"{given}: measured in {values[given]['unit']}, "
                                   f"the catalog says {entry['unit']}")
                values[given]["catalog_value"] = entry["value"]
                values[given]["catalog_hardware"] = entry["hardware"]
        fits = [one["detail"]["r2"] for one in rows.get("topology.recluster.per-node", [])]
        if fits and min(fits) < 0.95:
            values["topology.recluster.per-node"]["warning"] = (
                f"R2 {min(fits):.3f}: the cost is not a straight line, so a cost per node does "
                "not describe it")
    return values, missing


# --- how a result is judged: fixed before the results were seen ------------------------------

#: The largest accepted spread of the repeats, (largest - smallest) / median. A mean, a median or
#: a run of seconds repeats closely; a p99 near a millisecond is one slow sample and does not.
MAX_SPREAD: dict[str, float] = {
    "query.persistent-index.speedup": 0.15,
    "topology.recluster.per-node": 0.20,
    "topology.cluster-load.p99": 0.50,
    "policy.decision.p99": 0.30,
    "lineage.bulk-copy.throughput": 0.15,
    "collector.marginal-per-event": 0.25,
    "seal.log-verify.1m-entries.sqlite": 0.15,
    "seal.log-verify.1m-entries.postgres": 0.15,
    "diff.engine.100k-calls": 0.15,
    _CAPTURE: 0.10,
}
#: This value is itself a difference in percent, so its spread is in percentage points.
MAX_SPREAD_POINTS: dict[str, float] = {"metadata.rls-overhead.p50": 5.0}
#: The two orders of the capture sweep must agree this closely, or the order makes the number.
MAX_ORDER_DIFFERENCE = 0.10
MORE_IS_BETTER = frozenset({"x", "edges/s"})


def published(value: float, unit: str) -> float:
    """Three significant digits, rounded to the worse side, so the text never flatters."""
    if value == 0:
        return 0.0
    step = 10.0 ** (math.floor(math.log10(abs(value))) - 2)
    ratio = round(value / step, 6)  # else 4.56 / 0.01 = 455.99999999999994 loses a digit
    whole = math.floor(ratio) if unit in MORE_IS_BETTER else math.ceil(ratio)
    return float(f"{whole * step:.12g}")


def judge(summary: Mapping[str, Any]) -> list[Row]:
    """A verdict for each entry, from its repeats and rules that do not depend on the value.

    PUBLISH: the value, as measured, replaces the entry. ``worse`` says that it is worse than the
    catalog's; it is published all the same, and the limit is never loosened to fit it.
    NOISY or MISSING: no value is published from this run. The step may be measured once more, in
    full; the old and new repeats then count together and none is dropped. If they still fail
    the rule, the entry becomes a ``target`` with the reason.
    NOT-LINEAR: a cost per node does not describe the result, however well it repeats; the entry
    becomes a ``target`` with the reason.
    """
    values, verdicts = summary["values"], []
    for name in [*MAX_SPREAD, *MAX_SPREAD_POINTS]:
        one: Row = {"id": name, "verdict": "PUBLISH", "reasons": []}
        verdicts.append(one)
        lost = [m for m in summary["missing"] if m.startswith(f"{name}:")]
        if name not in values or lost:
            one.update(verdict="MISSING", reasons=lost or ["no value"])
            continue
        got = values[name]
        repeats, unit = got["repeats"], got["unit"]
        width = max(repeats) - min(repeats)
        if name in MAX_SPREAD_POINTS:
            spread, allowed = width, MAX_SPREAD_POINTS[name]
        else:
            spread, allowed = width / abs(statistics.median(repeats)), MAX_SPREAD[name]
        one.update(spread=spread, allowed=allowed, unit=unit)
        if spread > allowed:
            one["reasons"].append(f"spread {spread:.3g}, allowed {allowed:g}")
        if got["value"] <= 0:
            one["reasons"].append("a cost of zero or less is below what this method can see")
        if name == _CAPTURE:
            other = values.get(f"{name}/descending")
            if other is None:
                one["reasons"].append("the sweep in the other order is missing")
            elif abs(other["value"] / got["value"] - 1) > MAX_ORDER_DIFFERENCE:
                one["reasons"].append(f"the other order gives {other['value']:.3g} {unit}")
        if one["reasons"]:
            one["verdict"] = "NOISY"
        if "warning" in got:
            one["verdict"] = "NOT-LINEAR"
            one["reasons"].append(got["warning"])
        if one["verdict"] != "PUBLISH":
            continue
        one["value"] = published(got["value"], unit)
        if "catalog_value" in got:
            old = got["catalog_value"]
            one["catalog_value"] = old
            one["worse"] = one["value"] < old if unit in MORE_IS_BETTER else one["value"] > old
    return verdicts


def print_verdicts(verdicts: Sequence[Row]) -> int:
    """0 when every entry can be published as measured, worse or not; else 1."""
    for one in verdicts:
        text = f"{one['verdict']} {one['id']}"
        if "value" in one:
            text += f" = {one['value']:g} {one['unit']}"
            text += f" (spread {one['spread']:.3g}, allowed {one['allowed']:g})"
        if "worse" in one:
            text += f"; {'WORSE than' if one['worse'] else 'no worse than'} the catalog's "
            text += f"{one['catalog_value']:g}, from other hardware"
        print("; ".join([text, *one["reasons"]]))
    return 0 if all(one["verdict"] == "PUBLISH" for one in verdicts) else 1


def report(values: Mapping[str, Mapping[str, Any]], missing: Sequence[str]) -> None:
    for name, got in values.items():
        spread = " ".join(f"{v:.4g}" for v in got["repeats"])
        old = (f"; catalog {got['catalog_value']:g} on other hardware" if got["in_catalog"] else "")
        print(f"VALUE {name} = {got['value']:.4g} {got['unit']} "
              f"({got['statistic']} of {spread}){old}")
        if "warning" in got:
            print(f"CHECK {name}: {got['warning']}")
    for line in missing:
        print(f"MISSING {line}")


def measure(args: argparse.Namespace, declared: Mapping[str, str]) -> int:
    steps = [name for name in STEPS if not args.only or name in args.only]
    out: Path = args.out.expanduser().resolve()
    if out.exists() and any(out.iterdir()):
        print(f"{out} is not empty; results of two runs must not mix", file=sys.stderr)
        return 2
    raw, trial_dir = out / "raw", out / "trial"
    for folder in (raw, trial_dir):
        folder.mkdir(parents=True)
    problems = problems_before_start(steps, args.dsn)
    facts = machine_facts(declared, out)
    if not args.trial_only and facts["machine"] != args.require_machine:
        problems.append(f"this machine is {facts['machine']!r}, not {args.require_machine!r}")
    if problems:
        print("\n".join(f"REFUSED: {problem}" for problem in problems), file=sys.stderr)
        return 2
    facts["tools"] = tool_versions(steps, args.dsn)
    facts["repeats"] = args.repeats
    (out / "machine.json").write_text(json.dumps(facts, indent=2) + "\n")
    print(json.dumps(facts), flush=True)

    failed = []
    for name in steps:
        problem = run_step(name, True, args.dsn, trial_dir / name)
        print(f"trial {name}: {problem or 'ran'}", flush=True)
        if problem:
            failed.append(f"trial {name}: {problem}")
    if failed:
        print("REFUSED: a step fails at a tiny size; nothing was measured", file=sys.stderr)
        return 2
    if args.trial_only:
        print("TRIAL ONLY: every step runs; nothing was measured")
        return 0

    loads = []
    for n in range(1, args.repeats + 1):
        for name in steps:
            if STEPS[name].once and n > 1:
                continue
            try:
                load = wait_until_quiet()
            except StepError as exc:
                failed.append(f"{name} {n}: {exc}")
                print(f"FAILED {failed[-1]}", flush=True)
                continue
            started = time.monotonic()
            problem = run_step(name, False, args.dsn, raw / f"{name}-{n}")
            seconds = round(time.monotonic() - started, 1)
            loads.append({"step": name, "repeat": n, "load_before": load, "seconds": seconds})
            print(f"{'FAILED' if problem else 'ran'} {name} {n} in {seconds} s"
                  f"{': ' + problem if problem else ''}", flush=True)
            if problem:
                failed.append(f"{name} {n}: {problem}")
    values, missing = summarize(raw, args.repeats)
    complete = not failed and not missing
    (out / "summary.json").write_text(json.dumps({
        "complete": complete, "machine": facts, "values": values, "missing": missing,
        "failed": failed, "steps": loads,
    }, indent=2) + "\n")
    report(values, missing)
    print(f"{'COMPLETE' if complete else 'INCOMPLETE'}: {out / 'summary.json'}")
    return 0 if complete else 1


def _fact(text: str) -> tuple[str, str]:
    key, sep, value = text.partition("=")
    if not (key and sep and value):
        raise argparse.ArgumentTypeError(f"wanted KEY=VALUE, got {text!r}")
    return key, value


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Measure the `measured` SLO catalog entries again on one named machine.")
    parser.add_argument("--out", type=Path, help="a new or empty folder for the results")
    parser.add_argument("--require-machine", metavar="TYPE",
                        help="the instance type (DMI product name) this must run on")
    parser.add_argument("--repeats", type=int, default=3, help="repeats of each step (default 3)")
    parser.add_argument("--dsn", help="postgresql:// URL of a test server, as a superuser")
    parser.add_argument("--fact", type=_fact, action="append", default=[], metavar="KEY=VALUE",
                        help="a machine fact the system does not show, such as the volume type")
    parser.add_argument("--only", action="append", choices=list(STEPS),
                        help="run only this step (repeatable); the run is then INCOMPLETE")
    parser.add_argument("--trial-only", action="store_true",
                        help="only try every step at a tiny size; measures nothing")
    parser.add_argument("--list", action="store_true", help="list the steps and their values")
    parser.add_argument("--judge", type=Path, metavar="SUMMARY",
                        help="judge an earlier run's summary.json by the fixed rules; no measuring")
    parser.add_argument("--child", choices=list(STEPS), help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.list:
        for name, step in STEPS.items():
            print(f"{name}{' (once)' if step.once else ''}: "
                  + ", ".join(f"{given} ({how})" for given, how in step.gives.items()))
        return 0
    if args.judge:
        return print_verdicts(judge(json.loads(args.judge.read_text())))
    if args.out is None:
        parser.error("--out is required")
    if args.child:
        rows = STEPS[args.child].run(args.trial_only)
        args.out.write_text(json.dumps({"step": args.child, "rows": rows}, indent=1) + "\n")
        return 0
    if args.repeats < 2 and not args.trial_only:
        parser.error("--repeats must be at least 2: one value has no spread")
    if not args.require_machine and not args.trial_only:
        parser.error("--require-machine is required: a measurement names its hardware")
    return measure(args, dict(args.fact))


if __name__ == "__main__":
    raise SystemExit(main())
