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
```

`--out` must be empty or absent. Everything goes inside it:

```
<out>/
  capsules/run-00000/<run_id>/   one capsule per planned run
  home/registry.db               the lineage index for these runs
  home/audit.jsonl               (if anything audits)
  workload-report.json           the report described below
```

The script points `NOVAFABRIC_HOME` and `NOVAFABRIC_AUDIT_LOG_PATH` at `<out>/home`, unsets
`NOVAFABRIC_CAPSULE_DIR` and `NOVAFABRIC_DB_PATH`, and pins `NOVA_CAPTURE_LEVEL=standard`, so it
never writes to your real registry, capsule store or audit log.

| Exit code | Verdict | Meaning |
|---|---|---|
| 0 | `PASS` | Every planned run was generated, and every one passed every check |
| 1 | `FAIL` | At least one check failed (listed under `failures` in the report) |
| 2 | — | Bad arguments, an out-of-range spec, or a non-empty `--out` |
| 3 | `INCOMPLETE` | A budget stopped generation early. Every run that did execute was still verified |

## What it generates

`build_plan(WorkloadSpec)` is a pure function of the spec. The same spec always gives the same
plan, and `plan_digest` (sha256 over the canonical JSON of the plan) is the fixture identity.

| Spec field | Flag | Default | Hard limit |
|---|---|---|---|
| `seed` | `--seed` | 260 | — |
| `runs` | `--runs` | 8 | 10 000 |
| tool calls per run (`min_tools`..`max_tools`) | `--max-tools` | 1..4 | 64 |
| file events per run | `--max-file-events` | 0..3 | 64 |
| tool-argument payload sizes / weights | — | 32 B, 512 B, 4 KiB at 6:3:1 | 1 MiB each |
| asset pool (lineage topology) | `--asset-pool` | 6 | 10 000 |
| assets consumed per run | `--max-consumed` | 1..3 | the pool size |
| failure rate | `--failure-rate` | 0.125 | — |

Each planned run is one call of an `@agent`-decorated function (`novafabric.sdk.agent`). The
function makes its planned `@record.tool` calls, emits its `record.file_event` events, records
the planned asset consumption with `record_asset_consumption()`, and raises if it is a planned
failure. The capsule is then finalised by the same in-process path every `@agent` capture uses:
secret scan, `lineage.jsonl`, the lineage index, and `evidence_digests`. There is no hand-built
capsule. Nothing calls the network and nothing needs Docker or a server.

The payloads are low-entropy strings with a fixed marker. At the default `standard` capture
level a tool call keeps only an argument digest, so the oracle can check that no payload byte
reached the capsule. The script refuses to run at `forensic` or `air_gapped`, the levels that
keep tool arguments.

## What the oracle checks

`verify()` derives every expectation from the plan alone, recomputes every digest with
`hashlib`, and compares that with what NovaFabric stored:

| Check | Plan side | System read-back |
|---|---|---|
| One capsule per run | 1 | directories under `capsules/run-NNNNN/` |
| Manifest | status, `exit_code`, `tool_call_count`, the planned error type | `capsule.yaml` |
| Evidence bytes | sha256 of every file on disk, computed by the oracle | `evidence_digests` in `capsule.yaml` (every entry present and equal, no unlisted file) |
| Tool calls | count, name, and `sha256(canonical JSON)[:32]` of the planned arguments, written from its definition and not imported | `tool-calls.jsonl`, `io.novafabric.arguments_digest` |
| File events | operation, path, size | `file_events.jsonl` |
| Lineage in the capsule | the planned consumed assets | `consumed` edges in `lineage.jsonl` |
| Lineage index | the planned consumed assets | `LineageStore.all_edges()` for the run |
| Content protection | the payload marker | absent from every capsule file |

The report counts each outcome: `generated`, `acknowledged` (exactly one capsule directory),
`durable` (a parseable manifest that names its run and carries `evidence_digests`), `indexed`
(the lineage store holds exactly the planned edges), `verified` (every check passed),
`failed_as_planned`, `missing`, `partial`, `duplicate`, `tampered` and `payload_leaks`. Two
digests sum the result up. `content.expected_digest` comes from the plan and
`content.observed_digest` from the read-back. Neither depends on run ids or timestamps, so they
are equal exactly when the stored content matches the plan.

The oracle does not trust the manifest. An edit that also rewrites the matching
`evidence_digests` entry gets past the digest check, but not the plan comparison, so it still
fails.

## The report

`workload-report.json` (`schema: novafabric.scale-workload.report/v1`) records:

- `verdict`, `counts`, `failures` (the first 50; `failures_total` is exact) and the `content`
  digests;
- `fixture`: seed, `plan_digest` and the full spec;
- `harness`: the script's own sha256, git SHA, NovaFabric version, Python version, OS and
  architecture, and CPU count. It records no host name and no user paths;
- `command`, `limits`, `stopped_reason` and `not_run`;
- `bytes_written` and `timing`: the wall-clock seconds of each `@agent` call (capture plus
  finalisation), with the sample count and nearest-rank p50/p95/p99. These are informational.
  Nothing compares them with a threshold.

## Bounds

The spec limits in the table above are checked before anything is written. `--max-bytes`
(default 64 MiB of capsules) and `--max-seconds` (default 120 s) are checked **between runs**,
so one run can overshoot a budget before generation stops. When a budget stops it, the report
says `INCOMPLETE`, names the budget in `stopped_reason` and counts the runs that never ran in
`not_run`.

## Where it runs in CI

- **Every PR.** `tests/bench/test_scale_workload_oracle.py` generates 4 runs once per module.
  It checks that the clean tree verifies and that each broken copy fails: a flipped byte, a
  forgery that also rewrites `evidence_digests`, an unlisted file, a deleted capsule, a
  duplicated capsule, an edge deleted from the lineage store, and injected payload bytes. It
  also covers the budget stops, the capture-level refusal and the CLI exit codes.
- **Nightly.** The `synthetic-workload` job in
  [`.github/workflows/nightly-scale-gates.yml`](../../.github/workflows/nightly-scale-gates.yml)
  runs 250 runs (seed 260) and uploads `workload-report.json` as the
  `synthetic-workload-report` artifact. Any oracle failure fails the job. An `INCOMPLETE`
  result is a warning.

## What it does not cover

- **Server mode, Postgres, object storage and concurrent writers.** It writes in-process to the
  local filesystem and the SQLite lineage index only. The `postgres-scale` and
  `object-store-scale` nightly jobs cover those tiers separately.
- **Sealing.** No signing profile is configured, so the capsules are unsealed, and
  `nova verify` signature checks are not part of the run.
- **Model calls and the browser.** It makes no model calls, records no network events and
  renders nothing. For dashboard latency at 100K rows, see
  [Dashboard scale gate](dashboard-scale.md).
- **A "rejected" count.** A local in-process write has no ingest step that can refuse a
  record, so the report does not invent one.
- **Capacity.** The report says nothing about 1M runs or any other operating envelope.
  Larger `--runs` values are opt-in, and their numbers describe the machine that ran them.
