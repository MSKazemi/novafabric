# Synthetic workload and verification oracle

**Status:** experimental (added for #260). The script, its PR-CI test and the nightly job
work today; the report format may still change.

`scripts/scale_workload.py` generates a seeded, reproducible set of runs as **real capsules**,
then checks what NovaFabric stored against what was planned. Use it to see whether capture,
finalisation, the lineage index and the evidence digests still agree with each other when
there are many runs, and to get a reproducible fixture for a scale experiment.

It is a harness, not a benchmark. The timings it records are samples from the machine that
ran it. They are not thresholds, and they are not a capacity claim.

## Run it

```bash
# CI-sized default: 8 runs, seed 260, well under a minute
uv run python scripts/scale_workload.py --out /tmp/wl

# Larger and opt-in, still bounded
uv run python scripts/scale_workload.py --out /tmp/wl-big --runs 500 --seed 7 \
  --max-seconds 600 --max-bytes 1073741824

# Opt-in: seal every capsule with a throwaway local key and verify each seal
uv run python scripts/scale_workload.py --out /tmp/wl-sealed --seal

# Experimental: also read the capsules back through the in-process nova serve /api app,
# and sweep small sizes (times are report-only)
uv run python scripts/scale_workload.py --out /tmp/wl-api --api-readback --ingest-sweep 10,100,1000
```

`--out` must be empty or absent. Everything goes inside it:

```
<out>/
  capsules/run-00000/<run_id>/   one capsule per planned run
  home/registry.db               the lineage index for these runs
  home/audit.jsonl               (if anything audits)
  home/url_registry.yaml         classifies only the synthetic model host
  home/novaseal.yaml, home/keys/ (--seal only) the throwaway sealing identity and its Merkle log
  workload-report.json           the report described below
```

The script points `NOVAFABRIC_HOME` and `NOVAFABRIC_AUDIT_LOG_PATH` at `<out>/home` and
`NOVAFABRIC_URL_REGISTRY` at `<out>/home/url_registry.yaml`. It unsets `NOVAFABRIC_CAPSULE_DIR`,
`NOVAFABRIC_DB_PATH`, `NOVAFABRIC_SEAL_CONFIG` and `NOVAFABRIC_CAPTURE_WIRE_RESPONSES`, and pins
`NOVA_CAPTURE_LEVEL=standard`. So it never writes to your real registry, capsule store, audit log
or Merkle log, and never signs with your own key.

| Exit code | Verdict | Meaning |
|---|---|---|
| 0 | `PASS` | Every planned run was generated, and every one passed every check |
| 1 | `FAIL` | At least one check failed (listed under `failures` in the report) |
| 2 | — | Bad arguments, an out-of-range spec, or a non-empty `--out` |
| 3 | `INCOMPLETE` | A budget stopped generation or the oracle early. No check failed, but not every planned run was generated and checked |

## What it generates

`build_plan(WorkloadSpec)` is a pure function of the spec. The same spec always gives the same
plan, and `plan_digest` (sha256 over the canonical JSON of the plan) is the fixture identity.

| Spec field | Flag | Default | Hard limit |
|---|---|---|---|
| `seed` | `--seed` | 260 | — |
| `runs` | `--runs` | 8 | 10 000 |
| tool calls per run (`min_tools`..`max_tools`) | `--max-tools` | 1..4 | 64 |
| file events per run | `--max-file-events` | 0..3 | 64 |
| synthetic model calls per run | `--max-model-calls` | 0..2 | 64 |
| tool-argument payload sizes / weights | — | 32 B, 512 B, 4 KiB at 6:3:1 | 1 MiB each |
| asset pool (lineage topology) | `--asset-pool` | 6 | 10 000 |
| assets consumed per run | `--max-consumed` | 1..3 | the pool size |
| failure rate | `--failure-rate` | 0.125 | — |
| sealing | `--seal` | off | — |

Model-call counts and response sizes come from their own random stream (seeded from `seed`), so
adding them left every other planned value of a seed unchanged. The `plan_digest` of a given
seed did change, because the spec gained a field.

Each planned run is one call of an `@agent`-decorated function (`novafabric.sdk.agent`). The
function makes its planned `@record.tool` calls, emits its `record.file_event` events, makes its
planned model calls, records the planned asset consumption with `record_asset_consumption()`,
and raises if it is a planned failure. The capsule is then finalised by the same in-process path every `@agent` capture uses:
secret scan, `lineage.jsonl`, the lineage index, and `evidence_digests`. There is no hand-built
capsule. Nothing calls the network and nothing needs Docker or a server.

A model call is an `httpx` POST of a fixed chat-completion body to
`http://model.workload.invalid/v1/chat/completions`. The `.invalid` top-level domain is reserved
and never resolves, and the request never leaves the process: the client's transport is
`httpx.MockTransport`, which answers each planned request body with a planned response body (and
anything else with a 404). Capture records the call at `Client.send`, above the transport, as a
generic-wire model call (experimental, ADR-0324), exactly as it would record a call to a real
model host. The workload's URL registry classifies that one host and nothing else.

The tool-argument payloads are low-entropy strings with a fixed marker. At the default `standard`
capture level a tool call keeps only an argument digest, so the oracle can check that no payload
byte reached the capsule, the registry database or the audit log. The script refuses to run at
`forensic` or `air_gapped`, the levels that keep tool arguments. Model-call records keep their
prompts and responses at every capture level (see the capture-level table in the
[CLI reference](../cli-reference.md)), so the synthetic prompts and answers carry no marker and are
checked by digest instead.

With `--seal`, the script first creates a throwaway local sealing identity in `<out>/home` (the
`nova seal init` code path: a P-256 key, a local CA, `profile: local` and no timestamp
authority), so every capsule is sealed at finalisation without any network call. The key is
created for that run and lives only inside `--out`.

## What the oracle checks

`verify()` derives every expectation from the plan alone, recomputes every digest with
`hashlib`, and compares that with what NovaFabric stored:

| Check | Plan side | System read-back |
|---|---|---|
| One capsule per run | 1 | directories under `capsules/run-NNNNN/` |
| Manifest | status, `exit_code`, `tool_call_count`, the planned error type | `capsule.yaml` |
| Evidence bytes | sha256 of every file on disk, computed by the oracle | `evidence_digests` in `capsule.yaml` (every entry present and equal, no unlisted file) |
| Tool calls | count, name, and `sha256(canonical JSON)[:32]` of the planned arguments, written from its definition and not imported | `tool-calls.jsonl`, `io.novafabric.arguments_digest` |
| Model calls | count, and per call the request digest (sha256 over the canonical query and body, written from the ADR-0324 definition and not imported), status 200 and the sha256 of the planned response body | `model_call_count` in `capsule.yaml`; `model-calls.jsonl`: `io.novafabric.wire.request.digest`, `io.novafabric.wire.response` status and body chunks, record role `logical` |
| File events | operation, path, size | `file_events.jsonl` |
| Lineage in the capsule | the planned consumed assets | `consumed` edges in `lineage.jsonl` |
| Lineage index | the planned consumed assets | `LineageStore.all_edges()` for the run |
| Content protection | the payload marker | absent from every capsule file (`capsule.yaml` and `.seal/` included), and from every file under `<out>/home`: the registry database with its WAL files and the audit log. Files are read in 1 MiB chunks, never written; a file over 1 GiB fails the check instead of being skipped, and a scan that did not include `registry.db` fails as vacuous |
| Seal (`--seal` only) | a seal that verifies and binds this directory | recomputed without NovaSeal code: the DSSE signature under the workload's own certificate (not the one the envelope carries), the signed manifest against `capsule.yaml`, and the signed `evidence_digests` against the files. The Merkle log is not checked here; the `nova verify` read-back below covers it |
| Nothing extra | the planned runs only | no other capsule store under `capsules/` and no lineage rows of another run (checked when every executed run was looked at) |
| Whole streams | every record the oracle reads is a complete JSON object | `tool-calls.jsonl`, `model-calls.jsonl`, `file_events.jsonl`, `lineage.jsonl`: a last line without a newline, or a line that is not a JSON object, fails the `jsonl` check (the oracle never crashes on it) |

### Read-back through the `nova` CLI

The command line also reads every durable capsule back through the public `nova` CLI, so a
capsule the oracle accepts but the product rejects (or the other way round) fails the run. The
commands run in-process: the same Typer app the `nova` console script runs, invoked through
Click's test runner, with the workload's home, registry database and audit log as its
environment. They run before the home scan, so anything they write under the home is scanned
too.

| Check | Command | Passes when | Count |
|---|---|---|---|
| `cli_validate` | `nova validate <capsule>` | it exits 0 | `cli_validated` |
| `cli_lineage` | `nova lineage provenance <run_id> --kind run --depth 1 --edge-type consumed --output json` | it exits 0 and names exactly the planned consumed assets | `cli_lineage_matched` |
| `cli_verify` (`--seal` only) | `nova verify --json --seal-config <home>/novaseal.yaml <capsule>` | it exits 0 and reports `sealed`, `valid` and `capsule_binding_ok` all true | `cli_seal_verified` |

A command that raises instead of exiting is a failure that names the exception. From Python,
`verify(..., public_surfaces=True)` runs the same checks; the default is off. The dashboard
`/api` read path is not exercised.

The report counts each outcome: `generated`, `acknowledged` (exactly one capsule directory),
`durable` (a parseable manifest that names its run and carries `evidence_digests`), `indexed`
(the lineage store holds exactly the planned edges), `verified` (every check passed),
`failed_as_planned`, `missing`, `partial`, `duplicate`, `tampered`, `payload_leaks`,
`home_files_scanned`, `home_payload_leaks`, `sealed` (capsules whose seal verified; 0 without
`--seal`), `cli_validated`, `cli_lineage_matched` and `cli_seal_verified` (above), and
`not_verified` (runs the oracle's time budget left unchecked; see Bounds). Two
digests sum the result up. `content.expected_digest` comes from the plan and
`content.observed_digest` from the read-back. Neither depends on run ids or timestamps, so they
are equal exactly when the stored content matches the plan.

The oracle does not trust the manifest. An edit that also rewrites the matching
`evidence_digests` entry gets past the digest check, but not the plan comparison, so it still
fails.

### What "reproducible" means here

The same spec gives the same plan, the same `plan_digest` and, when every check passes, the same
`content.observed_digest`. The capsules themselves are **content-identical, not
byte-identical**: each generation gets new run ids, timestamps and durations, so
`capsule.yaml`, the trace and the lineage rows differ byte for byte. Compare two generations by
`plan_digest` and `content.observed_digest`, not by hashing the capsule directories.

## The report

`workload-report.json` (`schema: novafabric.scale-workload.report/v1`) records:

- `verdict`, `counts`, `failures` (the first 50; `failures_total` is exact) and the `content`
  digests;
- `fixture`: seed, `plan_digest` and the full spec;
- `harness`: the script's own sha256, git SHA and whether the tree differs from it
  (`git_dirty`), NovaFabric version, Python version, OS and architecture, CPU count and physical
  memory in bytes. It records no host name and no user paths;
- `not_covered`: what this run did not exercise, as `{id, reason}` entries (`tenants`,
  `server_mode`, `rejected_count`, `capacity` and the others under
  [What it does not cover](#what-it-does-not-cover); `sealing` only on an unsealed run). A
  `PASS` says nothing about them. The ids are also printed after the verdict line;
- `command`, `limits`, `capture` (`level` and whether `sealed`), `public_surfaces` (`checked`
  and the `commands` run), `stopped_reason`, `oracle_stopped_reason`, `unfinished_checks` (a
  read-back or sweep size that its budget stopped) and `not_run`;
- `bytes_written` and `timing`: the wall-clock seconds of each `@agent` call (capture plus
  finalisation), with the sample count and nearest-rank p50/p95/p99, and `oracle_s`, the
  wall-clock seconds of the whole check including the CLI read-back. These are informational.
  Nothing compares them with a threshold.

## API read-back and ingest sweep (experimental)

Both stages are off by default; a run without the flags is unchanged. Status: **experimental**
(implemented, unstable).

- `--api-readback` hard-links the generated capsules into `<out>/api-readback/capsules` (one
  flat directory, because `nova serve` lists the capsules directly under one directory; it
  copies when linking fails) and drives the `nova serve` ASGI app in-process with Starlette's
  `TestClient`: no socket, no subprocess. It pages `GET /api/runs` and checks the total, the
  exact set of run ids and each run's status against the plan, and fetches up to 20 runs through
  `GET /api/runs/{run_id}`. The app uses an empty registry database of its own, so this is the
  capsule-scan read path, not the lineage index (the CLI read-back covers that). Any mismatch is
  a failure (`api_count`, `api_missing_ids`, `api_unexpected_ids`, `api_status`, `api_detail`,
  `api_expected`) and the verdict is `FAIL`. The report gains an `api_readback` block, and
  `dashboard_api` leaves `not_covered`.
- `--ingest-sweep 10,100,1000` generates each size (1 to 10 000, at most 8 sizes) in its own
  sub-home under `<out>/sweep/n<size>/` and reads it back through the same API check. The
  report's `ingest_sweep.sizes` rows hold the generation seconds (`ingest_s`), `runs_per_s`
  and the read-back seconds. **These times are report-only: nothing compares them with a
  threshold.** The full oracle is not run per size, only the API read-back.
- A read-back or a sweep size that its budget stops checked nothing past the stop. It is listed
  in `unfinished_checks` and the verdict is `INCOMPLETE`, never `PASS`.

Not covered by either: authentication beyond the single throwaway bearer token, server mode,
concurrent clients, the dashboard UI, and any statement about capacity.

## Bounds

The spec limits in the table above are checked before anything is written. `--max-bytes`
(default 64 MiB of capsules) and `--max-seconds` (default 120 s) are checked **between runs**,
so one run can overshoot a budget before generation stops. When a budget stops it, the report
says `INCOMPLETE`, names the budget in `stopped_reason` and counts the runs that never ran in
`not_run`.

`--max-seconds` covers **generation only**. The oracle (every check, including the `nova` CLI
read-back) has its own budget, `--max-oracle-seconds` (default 300 s), checked **between
capsules**. When it is spent, the capsules not yet checked are counted in `not_verified` and
left out of both content digests, `oracle_stopped_reason` names the budget, and the verdict is
`INCOMPLETE`, never `PASS`. The home scan still runs. A run that sets a job timeout should keep
the sum of the two budgets, plus a few seconds of start-up, under it.

## Where it runs in CI

- **Every PR.** `tests/bench/test_scale_workload_oracle.py` generates 4 runs once per module.
  It checks that the clean tree verifies and that each broken copy fails: a flipped byte, a
  forgery that also rewrites `evidence_digests`, an unlisted file, a deleted capsule, a
  duplicated capsule, an edge deleted from the lineage store, a forged or dropped model-call
  record, payload bytes injected into a capsule, the registry database or the audit log, a home
  scan without the registry database, an unscannable file, and unsealed capsules checked as
  sealed. A 2-run `--seal` CLI run must verify, and a rebound forgery in it must fail the seal
  check and `nova verify`. The `nova` CLI read-back must agree on the clean workload and catch a
  lineage edge missing from the index and a partial record. A second generation from the same
  seed must give the same content digest with different run ids. It also covers the budget
  stops (generation and oracle), the capture-level refusal, the missing-URL-registry refusal and the CLI exit codes.
- **Opt-in, larger.** `NOVA_SCALE_WORKLOAD_RUNS=<n>` makes the same test file run the command
  line at `<n>` runs with `--seal`, so `nova verify` is read back too (bounded by the spec
  limits, `--max-seconds 1800`, `--max-oracle-seconds 1800`). CI does not set it. For
  example: `NOVA_SCALE_WORKLOAD_RUNS=200 uv run pytest tests/bench/test_scale_workload_oracle.py -k opt_in`.
- **Nightly.** The `synthetic-workload` job in
  [`.github/workflows/nightly-scale-gates.yml`](../../.github/workflows/nightly-scale-gates.yml)
  runs 250 runs (seed 260) with `--max-seconds 720 --max-oracle-seconds 240` inside its
  20-minute timeout, and uploads `workload-report.json` as the `synthetic-workload-report`
  artifact. Any oracle failure fails the job. An `INCOMPLETE` result is a warning.

## What it does not cover

- **Server mode, Postgres, object storage and concurrent writers.** It writes in-process to the
  local filesystem and the SQLite lineage index only. The `postgres-scale` and
  `object-store-scale` nightly jobs cover those tiers separately. For both servers, Postgres and
  concurrent clients on one machine, see [Mixed load](mixed-load.md).
- **Sealing by default, timestamps and cloud keys.** Capsules are unsealed unless you pass
  `--seal`, and the nightly job does not pass it. `--seal` uses a local key with no RFC 3161
  timestamp; KMS-backed profiles and timestamp authorities are not exercised.
- **Real model providers.** Model calls go to one synthetic generic-wire host through
  `httpx.MockTransport`. The OpenAI and Anthropic SDK hooks, other HTTP client libraries,
  streamed responses and provider-specific body shapes are not exercised.
- **The dashboard API, unless you pass `--api-readback`.** By default the read-back goes through
  the `nova` CLI only. The opt-in, experimental `--api-readback` checks `GET /api/runs` and
  `GET /api/runs/{run_id}` in-process; no other `/api` route is exercised.
- **The browser.** It renders nothing. For dashboard latency at 100K rows, see
  [Dashboard scale gate](dashboard-scale.md).
- **Tenants.** The issue asked for a tenant dimension; there is none, by design. The workload
  writes in local mode, which has no tenant: the local CLI and the local dashboard are
  single-tenant (see the [deployment matrix](deployment-matrix.md)). Tenant isolation lives in
  the Postgres metadata store and is tested there, not here: row-level security, the
  transaction-scoped tenant setting and the tenant in the runs primary key under
  `tests/metadata_store/`, which the CI `unit` job runs against a throwaway Postgres container.
  The two pgBouncer tests in `test_cross_tenant_isolation_pgbouncer.py` need `NOVA_INTEGRATION=1`
  and `NOVA_PGBOUNCER_DSN`. No workflow sets the DSN, so they skip everywhere, including the
  nightly `postgres-scale` job, which does set `NOVA_INTEGRATION=1`.
- **A "rejected" count.** A local in-process write has no ingest step that can refuse a
  record, so the report does not invent one.
- **Capacity.** The report says nothing about 1M runs or any other operating envelope.
  Larger `--runs` values are opt-in, and their numbers describe the machine that ran them.
