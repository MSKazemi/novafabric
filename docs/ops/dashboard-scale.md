# Dashboard scale gate — thresholds and how to run it

**Status:** works today (gate + thresholds shipped with ADR-0199).
**Per:** [ADR-0199](../decisions.md) — the
dashboard's scale contract (bounded queries, keyset cursors, watermark caching,
honest truncation).

The dashboard's latency posture is enforced by a seeded benchmark, not by hope:
`tests/bench/test_dashboard_scale_gate.py` seeds a deterministic **100 000-row
`runs_cache`** (spread over ~90 days) plus a **100 000-line dashboard audit
log**, mounts the serve app in-process (TestClient — measures query cost,
excludes network), and asserts p95 over 30 requests per endpoint (10 for the deep-cursor page).

## Thresholds (p95, 100K rows, in-process)

| Endpoint | Threshold | What it proves |
|---|---|---|
| `GET /api/runs?limit=100` (first page) | 100 ms | indexed page reads |
| `GET /api/runs/search?limit=100` | 100 ms | keyset search page |
| `GET /api/analytics/summary` (90-day window) | 250 ms | SQL day-bucket aggregation (expression index) |
| `GET /api/reports/throughput` | 300 ms | windowed GROUP BY pushdown (S2) |
| `GET /api/reports/executive-summary` | 300 ms | whole-window totals in one SQL row |
| `GET /api/reports/run-history?limit=1000` | 300 ms | bounded row-level page |
| same, ~50 pages deep via `cursor=` | 300 ms | keyset stays O(page), never O(offset) |
| `GET /api/audit?limit=200` (100K-line log) | 100 ms | reverse-block tail reads (S1) |

Changing a threshold is a release decision: update this table, the
`dashboard.*.p95` entry in `tests/bench/slo_catalog.toml` (the test reads its
thresholds from that catalog, never from its own constants), and
the "Scale characteristics" section of [`docs/dashboard.md`](../dashboard.md)
in the same PR (docs honesty rule).

## Running it

```bash
# Local (skipped by default so `make test-fast` is unaffected):
NOVA_DASHBOARD_SCALE=1 uv run pytest tests/bench/test_dashboard_scale_gate.py -v

# CI: the `dashboard-scale` job in .github/workflows/nightly-scale-gates.yml
# runs it nightly (03:00 UTC) and on workflow_dispatch.
```

The seeder (`seed_runs_cache`, `seed_audit_log` in the test module) is
importable for ad-hoc experiments — e.g. seeding a scratch registry to eyeball
dashboard behavior at 100K runs:

```bash
NOVA_DASHBOARD_SCALE=1 uv run python -c "
from pathlib import Path
from tests.bench.test_dashboard_scale_gate import seed_runs_cache
seed_runs_cache(Path('/tmp/scale-registry.db'))
"
nova serve --experimental --db-path /tmp/scale-registry.db
```

For correctness at volume rather than latency (real capsules written through the SDK, then
checked against a seeded plan), see [Synthetic workload and verification oracle](synthetic-workload.md).

## What the gate does NOT cover (honest limits)

- **Network + browser rendering** — TestClient is in-process; wire latency and
  React rendering are outside the gate. The frontend's own guards are
  virtualized tables and code-split tabs.
  CI checks those guards by count, not by timing: a bundle-size budget,
  bounded-DOM tests, and real-browser DOM, heap and listener budgets in Chromium
  against mocked responses (see [Performance budgets](../dashboard.md#performance-budgets-experimental--issue-261)).
- **Stale status in the browser** *(experimental)* — `tests/e2e/live-status.spec.ts`,
  in the same Chromium gate, checks that a run stream that cannot reconnect does not
  read as live, that a reconnect reloads runs created during the gap, and that a late
  answer for an older search does not replace the newer rows or total. The Runs list
  budgets run at widths 1440, 1024, 768 and 390; the budget numbers were measured at
  1440 and 390 only.
- **Cross-tenant isolation in the browser** *(experimental)* — `tests/e2e/tenant-isolation.spec.ts`,
  in the same Chromium gate, answers a mocked server by bearer token and checks that tenant A's
  Runs list never shows tenant B's run, and that a direct link to B's run shows a not-found
  (404) or refused (403) state with none of B's data. It tests the dashboard's handling of
  those answers; the server-side tenant checks are covered by the API tests, not here.
- **Lineage tab at 10,000 nodes** *(experimental, in the Chromium gate; measured on AWS 2026-12-12)* —
  `tests/e2e/lineage-budget.spec.ts` loads 5,000 mocked edges spanning 10,000 nodes and counts
  drawn graph nodes, table rows, outline items, mounted elements, heap, and heap/node/listener
  growth over tab switches; the explorer draws at most 240 nodes and states the 10,000 total.
  Its element and heap budgets are about 25% above one measured run (3,860 elements, 9.3 MB heap). INP, frame rate
  and a 100,000-node store stay NOT_RUN.
- **Interaction timing** *(NOT_RUN, not gated)* — INP, long tasks, frame rate, network
  bytes and graph rendering at 1,000 or more nodes are not measured.
- **Postgres tier** — the `/v0` API's keyset path is exercised by the existing
  `postgres-scale` nightly job; this gate is deliberately SQLite-only to prove
  the *local-first* tier holds at 100K rows.
- **1M-row tier** — ADR-0199 asserts SQLite must remain sufficient to ~1M rows;
  the revisit trigger for a columnar path (DuckDB/Parquet snapshot) is this
  gate failing after being re-seeded at 1M. Bump `N_RUNS` locally to probe.
