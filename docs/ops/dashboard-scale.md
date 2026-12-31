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

The seeded rows name no capsule directory, so these thresholds do not measure seal checks. Over
real capsules, the executive summary, cost burn, throughput and `/api/analytics/summary` also
look for a seal on every
run in the window and verify at most the newest 1,000 sealed ones (results are
[cached](../dashboard.md#broken-seals-in-the-run-lists-experimental)).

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

Every run ends with a "p95 against its limit" section: each measured p95, its limit, and the
share of the limit it used, for passing gates too.

The seeder (`seed_runs_cache`, `seed_audit_log` in the test module) is
importable for ad-hoc experiments — e.g. seeding a scratch registry to eyeball
dashboard behavior at 100K runs:

```bash
NOVA_DASHBOARD_SCALE=1 PYTHONPATH=tests uv run python -c "
from pathlib import Path
from tests.bench.test_dashboard_scale_gate import seed_runs_cache
seed_runs_cache(Path('/tmp/scale-registry.db'))
"
nova serve --experimental --db-path /tmp/scale-registry.db
```

For correctness at volume rather than latency (real capsules written through the SDK, then
checked against a seeded plan), see [Synthetic workload and verification oracle](synthetic-workload.md).

## What the run lists and the reports read (counted, on every change)

Latency on a shared machine says little about one change, so the work behind these pages is
also pinned as counts, in tests that run with the normal suite and need no large seed
(`tests/serve/test_run_list_and_report_work.py`, `tests/test_runs_index_full_pass_work.py`):

- Every read of the runs index has a page cache of up to 16 MB. SQLite's default is 2 MB.
- A page after a cursor reads as many rows as the first page, however deep it is.
- The run-history CSV never counts the matching runs, and reads each run about once.
- A text search that ends on its first page compares each command once.
- The pass over the store when `nova serve` starts writes only the rows that differ, so
  other commands can write to the registry meanwhile.
- That pass reads only the manifests that are new or changed since the last start
  (`tests/test_runs_index_manifest_stamp.py`). The first start after an upgrade reads all.

## Query and filter routes over many runs (measured, not a latency gate)

*Works today.* `/api/query`, a widget's data and the filter bar read the runs one at a time. One warm
request over 5,000 synthetic runs with 20 model calls each, on a loaded laptop (2026-12-24):

| Route | Added peak memory before | after | CPU after |
|---|---|---|---|
| `POST /api/query` | 169–219 MB | 22 MB | 5.5 s |
| same, `scope: tree` | 297–306 MB | 6–12 MB | 6.7 s |
| `GET /api/filter/runs` | 92–99 MB | 8–12 MB | 5.7 s |
| `GET /api/filter/suggest` | 81–92 MB | under 1 MB | 2.9 s |

CPU time is about what it was and still grows with the runs in the window; a shared server stops at the
limits in the [API reference](../api-reference.md). Reads of one server go one after another, so they
can wait for each other.

Listing the runs directory, with one file status per run, is not limited. CPU time of one listing on
the same loaded laptop (2026-12-24):

| Listing | Runs | CPU before | CPU after |
|---|---|---|---|
| Of the query routes, whole store | 50,000 | 0.12 s (4 MB) | unchanged |
| Of the query routes, last 7 days | 50,000 | 0.46 s (4 MB) | 0.9 s (17 MB) |
| Of the overview, analytics and reports | 50,000 | 4.0 s | 1.0 s |

With a time window, a shared server reads the start time of each run from its manifest and not from
the date of the folder, which a copy or a restore can change. It reads each manifest once and again
when it changes, and keeps the dates in `$NOVAFABRIC_HOME/query-index.db`, also for the next start.
CPU time to get the dates of 5,000 runs with a manifest of 2.6 KB, on the same laptop under a higher
load: 6.9 s the first time, 0.1 s after a restart. The dates took about 150 bytes per run.

## Diff of two long runs (measured, not a latency gate)

**Status:** works today; the numbers are one measurement each, not a promise.

How to repeat it:

```bash
# Engine, GET /api/diff and GET /api/runs/{id}, in a temporary directory
python scripts/bench_diff_scale.py --calls 100000 --shape sparse   # or loop, churn
# The Diff tab in Chromium against a mocked server (from ui/dashboard, after `npm run build`)
NOVA_DIFF_SCALE_CALLS=100000 npx playwright test -c playwright.gates.config.ts diff-scale.spec.ts
```

Machine for the numbers below: a laptop (AMD Ryzen 5 PRO 4650U, 12 threads, 30 GB, Linux
x86-64) that was running other work at the time (load 3 to 9), CPython 3.12, Node 24, Playwright
headless Chromium, 2026-12-18. "Calls" means model calls **and** tool calls per run; records are
small, so these show growth with the number of calls, not with the size of their content.

**Engine and API** (in-process, so without network time; measured before the responses were
streamed and before the limits below, with peak memory that includes the in-process
client's copy of each body):

| Calls per run | Shape | Diff engine | `GET /api/diff` | Response | `GET /api/runs/{id}` | Peak memory |
|---|---|---|---|---|---|---|
| 10,000 | sparse | 0.9 s | 1.1 s | 9 MB | 0.3 s (4 MB) | 186 MB |
| 100,000 | sparse | 10.0 s | 10.2 s | 95 MB | 2.6 s (36 MB) | 1.0 GB |
| 100,000 | loop | 9.7 s | 10.7 s | 94 MB | 2.6 s (36 MB) | 1.1 GB |
| 100,000 | churn | 11.6 s | 13.1 s | 95 MB | 2.8 s (37 MB) | 1.0 GB |

`churn` (no tool call has the same arguments in both runs) used to cost the square of the number
of calls when both runs called the same tools in the same order: 5.1 s at 10,000, 19 s at 20,000,
97 s at 40,000 (100,000 was not run; about 10 minutes by that growth). The engine now takes the
equal tool sequence as it is, with the same pairing.

**Runs that differ** *(works today)*. Exact alignment costs the square of the number of calls when a
few tool names or requests repeat and the two sequences differ, even by one call. The alignment now
has a fixed work limit. Under it the pairing is the same as before. Over it, a single forward pass
pairs equal calls and looks up to 256 calls ahead to get back in step after a difference (further
only where 16 calls in a row agree). That
pairing is not guaranteed to be the best one, so the report is marked: `approximate_alignment` in the
JSON and in `GET /api/diff`, and a notice in the `nova diff` output and on the Diff tab.

The aligner alone, on two runs whose sequences differ by one dropped call (CPython 3.12, the same
laptop at load 3 to 10, one measurement each). Tool calls repeat three names and none has equal
arguments in both runs; model calls repeat three requests. "Before" is the exact matcher with no
work limit; "after" is the aligner as shipped. Memory is how far the process's peak resident size
grew while both aligners ran, and, in brackets, the largest peak allocation of either
(`tracemalloc`, in a second pass):

| Calls per run | Time before: tool calls / model calls | Time after: tool calls / model calls | Memory before | Memory after |
|---|---|---|---|---|
| 1,000 | 0.06 s / 0.06 s | 0.06 s / 0.07 s | 0.7 MB (0.5 MB) | 0.6 MB (0.5 MB) |
| 10,000 | 5.7 s / 5.6 s | 0.10 s / 0.11 s (approximate) | 5.2 MB (4.5 MB) | 5.4 MB (4.5 MB) |
| 100,000 | 791 s / 812 s | 1.1 s / 1.0 s (approximate) | 57.8 MB (not measured) | 58.1 MB (49.0 MB) |

At 1,000 calls both are exact (the same pass, under the limit). What grew with the square of the
number of calls was time: the exact matcher took about 140 times as long at 100,000 calls as at
10,000, for ten times the calls. Memory grew in proportion to the number of calls, before and after.
On these inputs the bounded pass leaves the same call unpaired as the exact one (one call of run A
without a partner, none of run B). To repeat it:
`python scripts/bench_diff_scale.py --aligner-only --calls 100000`, with `--exact` for the unbounded
matcher (about 13 minutes per stream at 100,000 calls) and `--trace-memory` for the allocation peak.

The whole engine on the `churn-drop` shape of the script (`churn` with one tool call missing from run
B) took 1.0 s at 10,000 calls and 13 s at 100,000, with a peak of 106 MB and 781 MB. On an 8-vCPU
cloud VM that did nothing else, 100,000 calls took 9.39 s with a peak of 785 MB (slowest of 3 runs,
2026-12-25; `diff.engine.100k-calls` in the [SLO catalog](../slo.md)).

Where the limit falls, and the slowest exact case just under it:

| Two runs that differ like this | Exact up to about | Time there |
|---|---|---|
| three tool names, one call dropped | 6,300 calls | 2.6 s to 3.0 s |
| one repeated name, one call dropped | 4,400 calls | 4.2 s |
| distinct requests, 1 in 100 differ | 36,500 calls | 2.4 s |

The limit counts matching steps, not time, so the same two runs are always aligned the same way.
Comparisons over it that used to finish exactly are now approximate: 100,000 distinct model calls with
1 in 100 differing took 42 s exactly, and take 5 to 8 s approximately. Memory grows linearly with the number
of calls in both cases.

**Server memory for one comparison, inside the shared-server default record and byte limits** (one request in its own process,
the client keeping no body; both runs together; "emoji" means every text holds one, which makes
Python keep it at four bytes a character):

| Records | Bytes per record | Record files | Text | `GET /api/diff` peak | The diff, then both run details |
|---|---|---|---|---|---|
| 100,000 | 0.2 KB | 19 MB | ASCII | 271 MB | 271 MB |
| 100,000 | 0.6 KB | 59 MB | ASCII | 336 MB | 336 MB |
| 98,000 | 0.6 KB | 58 MB | emoji | 413 MB | 428 MB |
| 34,800 | 1.7 KB | 59 MB | ASCII | 216 MB | 239 MB |
| 34,800 | 1.7 KB | 59 MB | emoji | 367 MB | 455 MB |
| 9,400 | 6.2 KB | 58 MB | ASCII | 176 MB | 228 MB |
| 9,400 | 6.2 KB | 58 MB | emoji | 338 MB | 419 MB |
| 1,960 | 30 KB | 59 MB | ASCII | 165 MB | 241 MB |
| 1,960 | 30 KB | 59 MB | emoji | 333 MB | 430 MB |

A [shared server](../api-reference.md#long-runs-paging-and-the-comparison-limits) refuses above
100,000 records or 60,000,000 bytes (413) by default; a refused request peaked at 87 MB. A local
server has no limit unless one is set. To compare long agent runs on a shared server, raise the
byte limit (and the record and value limits as the runs need) and size its memory from this table.

A shared server also limits the values, nesting depth and manifest size it parses
([the limits and how to set them](../api-reference.md#long-runs-paging-and-the-comparison-limits)).
The table was measured before the value limit existed. The value limit counts structure, not text:
the generated records here hold about 22 values each, so 100,000 of them use about 2,200,000 of the
2,400,000 default values and the rows above stay inside it only for records of that shape. Runs whose
records hold more fields or nested arguments get 413 from the value limit first; raise
`--max-diff-values` for them.

The table is for one request. A shared server builds at most 2 comparisons at once by default
(`--max-diff-concurrency`; a further one is a 503). Two at once, comparing two runs of 29.5 MB each
(1.7 KB records, emoji), peaked at 811 MB.

**Sizing a shared server** *(the limits work today)*. The limits bound what a request may read. They
do **not** keep a request under 512 MB: ordinary large runs inside the default limits can need
**about 900 MB per request**. Peak resident memory of the server for one request on one run of 59 MB
of 1.7 KB records with an emoji in every text, each in its own process (idle about 160 MB; AMD Ryzen 5
PRO 4650U, CPython 3.12, synthetic run, one measurement each, 2026-12-19):

| Request | Peak |
|---|---|
| `GET /api/runs/{id}`, the whole run | 541 MB |
| `GET /api/runs/{id}/diagnose` | 809 MB |
| `POST /api/runs/{id}/replay/forensic` | 811 MB |
| `POST /api/compliance/export/aibom` | 809 MB |
| `GET /api/assure/{id}` | 875 MB |

Plan for more than one such request. Requests in progress at the same time can add up, and a process
does not always give memory back in between: after several of these requests in a row, one process
reached about 1.4 GB. To need less, lower the `--max-diff-*` limits. The limits cover only the
routes listed in the [API reference](../api-reference.md#long-runs-paging-and-the-comparison-limits),
and not the size of `outputs/` or `inputs/`. The energy, ledger, safety-case, Annex IV, NIS2, RoPA,
NIST AI RMF, governance-classify, HIPAA-proof, examiner, suggest-register, evidence-bind and
topology-seed routes are among them (works today): each file they load whole is held to the limits on
its own. Their memory has not been measured. The limits are per file. An ISO 42001 examiner export keeps
only the run id and asset name of each run in its period, and those are held to the byte limit
together. `nova server`
holds evidence export, replay, score submission and suggest-register to the same limits (works today;
memory not measured).

**One large file, by route** *(measured 2026-12-22; the limits work today)*. Added peak resident
memory of one request on a shared server with default limits, one run whose named file is 200 MB (AWS
`c7i.8xlarge`, CPython 3.12, synthetic sealed capsule, one measurement each, the request's response
discarded as it is sent):

| File (200 MB) | Request | Added before these limits | Now |
|---|---|---|---|
| `redaction-proof.json` | `GET /api/runs/{id}/redaction-xray` | 2.4 GB | refused (413) |
| `redaction-proof.json` | `GET /api/runs/{id}/trust-radar`, `GET /api/assure/{id}`, `POST /api/runs/{id}/validate`, `POST /api/evidence/{id}` | about 900 MB each | refused (413) |
| `redaction-proof.json` | `POST /api/evidence/{id}/verify`, on the bundle | 896 MB | refused (413) |
| `model-calls.jsonl` | `GET /api/runs/{id}/forensics-timeline` | 762 MB | refused (413) |
| `replay_result.yaml` | `POST /api/compliance/export/rocrate` | 582 MB | refused (413) |
| a file in `outputs/` | `POST /api/evidence/{id}/verify`, on the bundle | 524 MB | 3 MB |

A request on a run whose files are inside the limits can still need what the table above this one
shows. The lineage edges of one `run-lineage` answer are held to 8,000,000 bytes; an answer just
under that added about 50 MB, and `POST /api/lineage/export-prov` on a 12 MB `lineage.jsonl` about
85 MB. `POST /api/runs/{id}/verify` hashes files a piece at a time: it added at most 70 MB (a 12 MB
redaction proof), and about 2 MB for a 200 MB output.

**One run with a large file: v0.116.0 and now** *(measured 2026-12-24; the limits work today)*. Peak
resident memory that one request adds to a shared server with default limits. Each figure is the median
of 3 repeats, each in a fresh server process. "Now" is the code after v0.122.0 (commit `1f4f9a61ef`).
Machine: an AWS VM with 32 CPUs and 66 GB, CPython 3.12.16; synthetic data.

| Request | File | v0.116.0 | Now |
|---|---|---|---|
| `GET /api/runs/{id}/redaction-proof` | 12 MB `redaction-proof.json` | 63 MB | 63 MB |
| same | 200 MB | 1,085 MB | refused (413), 0.1 MB |
| `GET /api/runs/{id}/scan-secrets` | 12 MB `redaction-proof.json` | 64 MB | 64 MB |
| same | 200 MB | 1,092 MB | refused (413), 0.1 MB |
| `GET /api/cost/report?run_id={id}` | 12 MB `model-calls.jsonl` | 79 MB | 58 MB |
| same | 200 MB | 1,330 MB | no total (200, with the reason), 0.1 MB |
| `GET /api/runs/{id}/run-lineage` | 7.5 MB `lineage.jsonl` | 60 MB | 57 MB |
| same | 12 MB | 97 MB | refused (413), 46 MB |
| same | 200 MB | 1,628 MB | refused (413), 45 MB |
| `GET /api/runs/{id}/file/outputs/…`, text | 12 MB, first 5 MB sent | 14 MB | 14 MB |
| same | 200 MB, first 5 MB sent | 13 MB | 14 MB |
| the same, `.jsonl` | 12 MB, first 5 MB sent | 37 MB | 37 MB |
| same | 200 MB, first 5 MB sent | 37 MB | 38 MB |
| `POST /api/runs/{id}/verify` | 12 MB or 200 MB in `outputs/` | not measured | 2.1 MB |
| `POST /api/evidence/{id}` | 12 MB in `outputs/` | 0.6 MB | 2.1 MB |
| same | 200 MB | 0.6 MB | 2.2 MB |

Memory did **not** fall everywhere. A 12 MB file is inside the limits, and the two redaction routes and
the cost report still add about 5 times its size. Files from `outputs/` cost what they did. Evidence
export adds more than before, though little. A refused `run-lineage` still adds about 45 MB, because it
reads edges up to the limit first. To repeat it, on Linux with at least 16 GB of memory, not on a laptop:

```bash
git worktree add ../nova-old v0.116.0
python scripts/bench_serve_memory.py --tree ../nova-old --label v0.116.0 --out before
python scripts/bench_serve_memory.py --tree . --label now --out after --before before.json
```

**The audit routes, and one figure for each other large file** *(measured 2026-12-23)*. One run, one
request per process (for the EU AI Act export the exporter alone, called directly), added peak resident
memory (Linux laptop, AMD Ryzen 5 PRO 4650U, CPython 3.14, one measurement each, synthetic data).

| Request | File | Before | Now |
|---|---|---|---|
| `POST /api/compliance/euaiact/export` | 200 MB `model-calls.jsonl` | 390 MB | 1 MB |
| `GET /api/compliance/audit/coverage`, shared defaults | 200 MB `model-calls.jsonl`, short lines | 821 MB | 7 MB |
| `POST /api/compliance/audit/bundle`, shared defaults | 200 MB in `outputs/` | 198 MB | refused (413), 7 MB |
| `POST /api/runs/{id}/verify` | 200 MB `redaction-proof.json`, `model-calls.jsonl` or `trace.jsonl` | — | 6 MB |

A 200 MB file in `outputs/` added at most 25 MB (`GET /api/runs/{id}/file/…`, which sends at most
5 MB) to the run detail, verify, validate, evidence export and verify, evidence cart, replay and
RO-Crate, C2PA, AI-BOM and HIPAA-proof routes: they read it in pieces or not at all, so it has no
byte limit of its own there.

**The 100,000-calls-per-run case needs raised limits on a shared server.** It is 400,000 records,
78 MB and about 8,800,000 values with these small records, so the shared-server default refuses it
and `nova diff` compares it. With
`--max-diff-calls 400000 --max-diff-bytes 80000000 --max-diff-values 9000000` the diff and both run
details peaked at 825 MB. The 100,000-call figures on this page were taken with the limits out of the way.

**Browser** (the Diff tab, responses mocked, so no server limit applies: from a real server the
100,000-call rows need the limits raised as above; one pair in 100 changed unless said). "Before" is
the dashboard without the bounded lists and the row window:

| Calls per run | Mounted elements | JS heap | Render after the responses | Longest task | One "Next difference" |
|---|---|---|---|---|---|
| 10,000, before | 95,549 | 77 MB | 0.44 s | 292 ms | 87 ms |
| 10,000, now | 6,451 | 17 MB | 0.22 s | 77 ms | 34 ms |
| 10,000, every pair changed, before | 234,024 | 240 MB | 0.87 s | 702 ms | 1,257 ms |
| 10,000, every pair changed, now | 10,932 | 23 MB | 0.23 s | 68 ms | 45 ms |
| 100,000, before | 941,549 | 752 MB | 3.0 s | 2.3 s | 1,016 ms |
| 100,000, now | 8,684 | 104 MB | 0.91 s | 661 ms | 39 ms |
| 100,000, every pair changed, now | 10,932 | 131 MB | 0.96 s | 663 ms | 53 ms (74 ms for a step that moves the window) |

Both tables of the aligned view draw at most 300 rows; the rows outside are counted above and
below them, the table declares its full row count to assistive technology, and Previous/Next and
the arrow keys reach every differing pair.

The Console programme's candidate target is an interaction within 200 ms, and the steps measured
here are within it. Loading a 100,000-call comparison still has one task of about 0.66 s. These are
single timed actions, not Interaction to Next Paint (INP); at these sizes INP, frame rate and
screen-reader behaviour with real assistive technology are NOT_RUN. For two runs of 5,000 calls see
[Interaction times on a real server](#interaction-times-on-a-real-server).

**Choosing runs on a 100,000-run store:** the Diff tab loads one page (the newest 100 runs), mounts
about 300 elements and answers a keystroke in the run field in 14 ms. An older run is not offered by
the picker; type or paste its id.

`tests/e2e/diff-scale.spec.ts` runs in the Chromium gate at 10,000 calls, with few and with every
pair changed. It fails on mounted elements and on keyboard reach, never on timings.

## Browser fixture and variants not run

**Status:** experimental (the browser gate); the table of variants is current as of 2026-12-18.

The browser numbers come from a synthetic, public-safe population built in
`ui/dashboard/tests/e2e/fixtures/scale.ts` and served by Playwright route interception (no
`nova serve`): a reported total of 100,000 runs, one capsule with 5,000 events and a lineage
store of 10,000 nodes. The browser is the Chromium that the locked `@playwright/test` version
installs. The measured values, and the machines and dates they were measured on, are recorded in
`ui/dashboard/browser-budget.json`. To repeat it, from `ui/dashboard/`:

```bash
npm ci && npm run build
npx playwright install chromium
npm run test:browser-gates
```

A variant marked **NOT_RUN** has no result. It is not a pass.

| Variant | State |
|---|---|
| 30 minutes of continuous scrolling, searching and rapid filter changes | **NOT_RUN**. The gate's longest repetition is twelve Runs → Registry → Runs switches (and the same for Lineage) |
| 1,000,000 synthetic runs, server or browser | **NOT_RUN** |
| 100,000 rows held by the Runs list | Not reachable: the list stops at 500 rows. The 100,000 is the total the mocked server reports |
| Interaction delay and time until the result is shown, against a real `nova serve` | Measured on one machine, three runs, no budget: [the times](#interaction-times-on-a-real-server). The in-process gate above times the server alone |
| Time of three interactions on the mocked data (open a run, select an event, change the filter) | Reported by the gate in the job summary, without a budget. Three runs on one machine are [recorded](../dashboard.md#interaction-times-on-mocked-data) ([how to take them](#times-on-mocked-data)) |
| Long tasks, frame rate, network bytes and memory against a real server | **NOT_RUN**: [the same script](#measure-interaction-delay-frame-rate-bytes-and-memory) measures them, no result is recorded yet, and none has a budget. Single timed diff steps are [above](#diff-of-two-long-runs-measured-not-a-latency-gate) |
| A lineage or topology graph of 100,000 nodes | **NOT_RUN** |
| Budgets measured at 768 px and 1024 px | **NOT_RUN**. Those widths are checked against the 1440 px and 390 px budgets |
| Browsers other than Chromium | **NOT_RUN** |

### Measure interaction delay, frame rate, bytes and memory

**Status:** experimental. The interaction times of three runs are
[recorded below](#interaction-times-on-a-real-server); no result of a full run (frame rate, bytes,
memory, topology) is recorded here yet.

`ui/dashboard/tests/live/dashboard-perf.spec.ts` fills a throwaway home with 100,000 indexed
runs, two runs of 5,000 calls and 10,000 lineage nodes (`scripts/seed_dashboard_perf_store.py`),
starts a real `nova serve` on it and drives the dashboard in Chromium with real mouse and
keyboard input. The topology viewer gets servers of its own, with 1,000 and 10,000 nodes.

```bash
uv sync --extra serve             # at the repository root
cd ui/dashboard
npm ci
npm run build:dashboard
npx playwright install chromium
npm run test:perf                 # on a machine that does nothing else
```

It prints the machine's facts and a table with the median, the 95th percentile and the worst value of:

| Measured | For |
|---|---|
| Interaction delay (the Event Timing API, as INP uses it), longest task, time until the result is shown | Runs search and filter, opening a run, Trace, selecting an event, Diff, Lineage, Topology |
| Frame rate, 95th percentile and longest frame | Scrolling 500 runs, panning the lineage and topology graphs |
| Bytes and requests, on a first and a second visit | Home, Runs, a run, Trace, Diff, Lineage, Topology |
| JS heap, DOM nodes and listeners after a forced garbage collection | 20 view changes |

`test-results/perf/dashboard-perf.json` holds the same numbers. **No number has a pass mark:**
they are times of one machine. The run fails only when something could not be measured, and lists
that as NOT_RUN. In a browser that cannot draw the topology graph it reads "not measured: no WebGL".
Headless Chromium draws WebGL in software, so the topology frame rate is not
that of a machine with a GPU. `NOVA_PERF_RUNS`, `NOVA_PERF_GRAPH_NODES` and `NOVA_PERF_REPEATS`
change the sizes (`NOVA_PERF_RUNS=1000000` for a million runs).

To measure only the interactions, three times, each on a new store and a new server:

```bash
npm run test:perf -- -g "interactions|report" --repeat-each=3
```

The parts left out are listed as NOT_RUN. The reports are `dashboard-perf.json`,
`dashboard-perf-run2.json` and `dashboard-perf-run3.json`, and `dashboard-perf-spread.json` shows how
far the three runs are apart. Set no budget from a single run.

### Interaction times on a real server

**Status:** measured on 2026-12-25 on one machine; not gated, no budget.

Taken with the command above on a development build of that day: 100,000 indexed runs, two runs of
5,000 calls and 10,000 lineage nodes. Three runs, each on a new store and a new server, with 20
repeats each. Intel Xeon Platinum 8488C (32 threads, 66 GB), Chromium 159.0.8154.6 headless,
1440×900, server and browser on the same machine. Milliseconds, one value per run:

| Interaction | Delay, median | Delay, p95 | Until shown, median | Until shown, p95 | Slowest sample (delay / shown) |
|---|---:|---:|---:|---:|---:|
| Runs: type a search and press Enter * | 24 · 32 · 36 | 96 · 72 · 72 | 348 · 346 · 361 | 628 · 546 · 662 | 488 / 855 |
| Runs: press the "failure" filter * | 16 · 16 · 16 | 24 · 24 · 24 | 18 · 18 · 26 | 27 · 28 · 27 | 24 / 78 |
| Open a run (30 calls) * | 16 · 16 · 16 | 32 · 24 · 32 | 22 · 21 · 20 | 30 · 29 · 30 | 32 / 47 |
| Open a run (5,000 calls) * | 16 · 16 · 16 | 24 · 24 · 24 | 77 · 77 · 77 | 128 · 129 · 127 | 24 / 143 |
| Trace: open the tab (5,000 calls) * | 80 · 80 · 80 | 96 · 80 · 80 | 65 · 65 · 66 | 93 · 68 · 70 | 96 / 93 |
| Trace: select a call (5,000 calls) * | 24 · 24 · 24 | 24 · 24 · 24 | 17 · 18 · 18 | 19 · 18 · 19 | 24 / 19 |
| Events: open the tab (5,000 calls) * | 56 · 56 · 56 | 64 · 64 · 64 | 50 · 50 · 50 | 54 · 52 · 55 | 64 / 56 |
| Events: select an event (5,000 calls) * | 24 · 24 · 24 | 24 · 24 · 24 | 23 · 23 · 22 | 26 · 26 · 25 | 24 / 26 |
| Diff: compare two runs (5,000 calls each) | 16 · 16 · 16 | 16 · 24 · 16 | 503 · 493 · 479 | 524 · 518 · 518 | 24 / 557 |
| Diff: press "Next difference" | 16 · 16 · 16 | 16 · 16 · 16 | – | – | 16 / – |
| Lineage: press "Show more" (10,000 nodes loaded) | 24 · 32 · 28 | 32 · 32 · 32 | 70 · 69 · 70 | 75 · 93 · 78 | 32 / 96 |
| Lineage: click a node | 24 · 24 · 24 | 32 · 32 · 32 | – | – | 40 / – |
| Lineage: switch to the table | 40 · 40 · 40 | 40 · 40 · 48 | 39 · 39 · 39 | 40 · 40 · 49 | 272 / 271 |

- **Delay** is from the input to the next paint; 16 means "at most 16". **Until shown** is from the
  last input to the first frame with the result, the server's answer included; "–" means not timed.
- **A repeat is missing.** In the first run, one repeat of the rows marked * ended on a 120 s wait
  before its first sample. It is a failure, not a slow sample, and its cause is not proven. Those rows
  have 19 samples in that run, so there the p95 is the worst sample. The build measured could also lose
  a character typed into the Runs search while the page stalled; that is fixed since.
- Two single samples had a delay over 200 ms: a search (488) and the switch to the lineage table (272).
- These are times of one type of machine. They say nothing about a real network, a slower computer, a
  GPU, another browser or frame rate.

### Times on mocked data

**Status:** experimental; three runs on one machine are in the dashboard guide, under
[Interaction times on mocked data](../dashboard.md#interaction-times-on-mocked-data).

The browser gate times three interactions on its mocked data (open a run, select an event, change
the status filter) and writes them to the job summary with the machine, the browser and what they do
not measure. To see how far three runs are apart, on a machine that does nothing else, after
`npm run build` in `ui/dashboard/`:

```bash
npm run test:browser-gates -- --project=timing --no-deps --repeat-each=3
node scripts/browser-budget-summary.mjs
```

The runs follow one another, and the summary puts runs of the same machine, browser and commit in
one table. The mocked server answers at once, so do not compare these times with those of a real
server. Set a budget only from three runs on a machine like the one that will check it.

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
- **No request outside the app's origin** *(experimental; runs in the browser-gates job,
  Chromium)* — `tests/e2e/network-requests.spec.ts` records every request the
  page makes while it boots, opens each of the 30 tabs, and pages a 100,000-run Runs list (mocked
  server), and fails on any request that is not same-origin or `data:`/`blob:`. A control request to
  another origin must be counted and is blocked, so the check cannot pass by counting nothing.
  Request and API-call counts of the Home boot, of each tab and of four "Load more" clicks have
  budgets in `ui/dashboard/browser-budget.json` (`network`), about 25% above the counts measured
  on 2026-12-23. The run stream's retries are not counted, because the mock serves no stream.
  This checks the browser side only; it does not measure a real server.
- **Interaction timing** *(not gated)* — the Chromium gate reports the time of three interactions
  on mocked data, without a budget. Interaction times on a real server were measured
  [once, on one machine](#interaction-times-on-a-real-server), and nothing fails when they get worse.
  Frame rate, network bytes (the sizes of responses; only request counts are budgeted) and graph
  rendering at 1,000 or more nodes are NOT_RUN: no result is recorded.
- **Postgres tier** — the `/v0` API's keyset path is exercised by the existing
  `postgres-scale` nightly job; this gate is deliberately SQLite-only to prove
  the *local-first* tier holds at 100K rows.
- **1M-row tier** — ADR-0199 asserts SQLite must remain sufficient to ~1M rows;
  the revisit trigger for a columnar path (DuckDB/Parquet snapshot) is this
  gate failing after being re-seeded at 1M. Bump `N_RUNS` locally to probe.
