# Benchmarks

Each section gives the command that re-runs its figures, or says that there is none.
**If you cannot re-run a number, treat it as marketing, not measurement** — including
these.

Except where a section says otherwise, the figures below were measured on one machine on
**2026-08-05** with NovaFabric **0.100.1**. They are *not* a promise about your hardware;
they are a starting point and a method.

> **Hardware, stated because it changes every number:** 13th Gen Intel Core
> i7-13700 (24 threads), 62 GB RAM, Linux 6.8.0, Python 3.12. A CI runner has
> roughly a sixth of these cores and produces materially slower numbers — see
> [what we do *not* claim](#what-we-do-not-claim).

---

## 1. Capture overhead

**The question that matters:** how much does wrapping a workload in
`nova capture` cost?

```bash
uv run pytest tests/bench/test_capture_overhead_gate.py \
  --benchmark-json=capture.json
```

Measured over 30 full captured runs of a trivial command through
`CaptureOrchestrator(fast_emit=True)` (the CI gate now takes 60 rounds, so two noisy rounds
on a shared runner no longer decide its p95):

| | ms |
|---|---|
| Min | 123.6 |
| **Median** | **168.8** |
| Mean | 165.3 |
| Max | 215.9 |
| Std dev | 26.9 |

**CI gate: p95 < 2000 ms**, enforced on every pull request by the
`capture-overhead-gate` job. The measured median sits about 12× under the
ceiling — the gate is deliberately loose because it must also pass on a shared
CI runner, and a gate that flakes gets ignored.

**Read this honestly.** This is the cost of capturing a run that records almost
nothing: process setup, hook installation, environment lock, redaction scan, and
capsule write. It does not grow with how long the workload runs, so it shrinks
against a longer one: 168.8 ms is under half a percent of a 40-second agent run.
What a run records does add to it, because the scan and the digests read the
records and files (see [Redacting a run of tiny values](#redacting-a-run-of-tiny-values)).
It is measured inside a running Python process, so it is **not** the cost of the
`nova capture` command. That was
[2.3 to 2.7 seconds](#openai-compatible-and-gemini-sdk-calls-experimental) in the
measurement below, or 6 to 7 percent of the same 40 seconds. For a workload that
finishes in 10 ms, either one dominates. **NovaFabric is not built for capturing
10 ms workloads.**

### OpenAI-compatible and Gemini SDK calls (experimental)

```bash
uv sync --all-extras
uv run python scripts/bench_capture_overhead_providers.py --pairs 30 --out overhead-providers.json
```

Each pair runs one SDK workload (chat, streamed chat and tool call, five rounds) twice
against a loopback provider, without and with `nova capture`, and the script reports the
paired differences in milliseconds: for the whole process, and for the SDK calls alone.
It stops with an error if either arm did not make the expected requests or the captured run
did not record every call. The payloads are synthetic, so the result says
nothing about a vendor's latency. **The vendors' real APIs were not tested**, here or in the
[replay support matrix](architecture/replay-modes.md#support-matrix).

Measured on 2026-12-24 with a development build of NovaFabric (commit `9ed729c35bb`),
`openai` 3.74.1 and `google-genai` 2.34.0, on one AWS virtual machine (c7i.8xlarge: Intel
Xeon Platinum 8488C, 32 virtual CPUs, Python 3.12.16). 30 pairs of 15 calls each, after 2
discarded pairs. Times are in milliseconds; "added" is the paired difference, capture minus
control:

| | Control median | Capture median | Added median | Added p95 | Added min | Added max |
|---|---|---|---|---|---|---|
| OpenAI-compatible, whole process | 532.3 | 2862.7 | **2329.6** | 2346.1 | 2293.8 | 2349.5 |
| OpenAI-compatible, 15 SDK calls | 72.5 | 63.6 | **-9.2** | -6.6 | -12.0 | -6.2 |
| Gemini, whole process | 848.4 | 3539.6 | **2689.6** | 2744.0 | 2635.9 | 2775.9 |
| Gemini, 15 SDK calls | 262.5 | 277.5 | **15.0** | 17.3 | 7.6 | 20.0 |

- **Almost all of the cost is outside the calls.** The command added 2.3 to 2.8 seconds to
  every run. The whole-process time includes starting the `nova` command, installing the
  hooks and writing the capsule; the script does not split it further. It depends on the
  machine. An older test found a larger figure on a VM that no longer exists, where every
  capsule was also sealed with a cloud key and timestamped; it is not comparable with the
  rows above, and the [SLO catalog](slo.md) now lists it as a target, not a measurement.
- **For the calls, read "about a millisecond or less each", not a speed-up.** The median difference
  per call is 1.0 ms for Gemini and -0.6 ms for the OpenAI-compatible SDK. The negative value
  was there in all 30 pairs, so it is not noise, but it does not mean that capture makes calls
  faster. One possible reason, not checked, is that capture does some of the SDK's first-call
  loading before the timer starts.
- **Not measured:** real vendor APIs, async clients, errors and retries, large payloads,
  parallel calls, sealing, memory use, and any other machine. This is one run on one machine,
  not a guarantee.

### Recording the git commit (experimental)

With [`NOVAFABRIC_CAPTURE_GIT=on`](cli-reference.md#recording-the-git-commit-experimental),
`nova capture` waits for git before it starts your command. This script times that step, and the
whole start of a command with the switch off and on, in throwaway repositories:

```bash
uv run python scripts/bench_git_context.py --calls 100 --starts 50 --hanging-calls 5
```

Measured on 2026-12-25 with a development build of NovaFabric (commit `11a5e60d60c`) on one AWS
`c7i.8xlarge` VM in `us-east-2`: Intel Xeon Platinum 8488C (32 virtual CPUs), Linux 7.0.0,
Python 3.12.16, git 2.43.0, ext4 on the root disk. No other test job ran on it; the one-minute load
average was 0.6 before and 1.5 after.

**Added to the start of a command.** The time from launching `nova capture` to the first line of
the command, in repositories with nothing changed. Each row is 50 pairs, one start with the switch
off and one with it on, the order swapped from pair to pair, after one pair that does not count.
"Added" is the difference within a pair. Times are in milliseconds:

| Tracked files | Off: median / p95 | On: median / p95 | Added: median | Added: p95 |
|---|---|---|---|---|
| 100 | 2048 / 2074 | 2050 / 2073 | 4.5 | 26.6 |
| 1,000 | 2045 / 2063 | 2051 / 2069 | 3.9 | 47.2 |
| 10,000 | 2045 / 2077 | 2056 / 2087 | 8.0 | 60.5 |

The switch adds little to a start of about 2 seconds, and single starts differ from each other by
more than it adds. For what git itself takes, read the next table.

**The git step alone.** 100 calls per row, except 5 for the last:

| Repository | Median | p95 | Max |
|---|---|---|---|
| Switch off, any of the sizes below | 0.001 | 0.001 | 0.014 |
| 100 files, nothing changed | 5.8 | 6.5 | 7.3 |
| 1,000 files, nothing changed | 7.5 | 8.4 | 8.7 |
| 10,000 files, nothing changed | 14.0 | 15.4 | 16.8 |
| 100 files, all with a new time | 6.2 | 6.9 | 7.2 |
| 1,000 files, all with a new time | 12.1 | 12.7 | 13.1 |
| 10,000 files, all with a new time | 73.0 | 74.8 | 77.2 |
| A git that never answers | 3005.2 | 3005.3 | 3005.3 |

- **The wait has a limit.** All git calls of one capture share 3 seconds. After that git is
  stopped, the capsule has no `git` object and your command starts. Stopping git can take up to
  another half second.
- **A new time with the same content** (for example after files are copied) makes git read every
  such file again, on every capture, because NovaFabric does not let git update its index.
- **A slower or busy machine waits longer.** On 2026-12-24, on a 12-thread laptop with a load
  average near 10, the step took a median of 50 ms with 10,000 unchanged files and 159 ms when all
  had a new time.
- **Not measured:** a cold disk cache, a network file system, files larger than 1 KiB, many
  untracked files, and larger repositories. Expect these to be slower, up to the limit.

### Redacting a run of tiny values

`nova redact` and the scan at the end of a capture read every record. This script times
`nova redact` on made-up runs that are nearly all tiny JSON values, without the start of the process:

```bash
uv run python scripts/bench_redact.py --mb 2 8
```

Measured on 2026-12-25 with a development build of NovaFabric (commit `9887b0161b6` with the change
that puts all signatures back in one pass) on one laptop: AMD Ryzen 5 PRO 4650U (12 threads),
Linux 7.0.0, Python 3.12.3. **The laptop was in use**, with a load average of 23 before and 20
after, and three of these processes ran at once. One run of each; seconds of CPU, wall time in brackets:

| Nearly all of the run is | 2 MB | 8 MB | Findings in 8 MB |
|---|---|---|---|
| empty objects (`{}`) | 2.7 (4.1) | 7.3 (9.7) | 0 |
| small named numbers | 2.8 (4.1) | 7.8 (9.6) | 0 |
| model calls of one short signed `thinking` block | 4.6 (6.2) | 14.5 (18.0) | 0 |
| records that each hold one made-up key | 11.5 (17.9) | 43.8 (49.6) | 275,862 |

- **Time follows the size.** Four times the size took 2.7 to 3.8 times the CPU.
- **Not measured** on the laptop: an idle machine, runs over 8 MB, and large files in `outputs/`.

On 2026-12-26 the same script, with `--mb 8 32`, ran a development build of NovaFabric (commit
`b9f8ba07523`) on one AWS VM in `eu-central-1` with 32 virtual CPUs (Linux 7.0.0, Python 3.12.16),
at a load average between 1.0 and 2.2. One run of each, wall time in seconds:

| Nearly all of the run is | 8 MB | 32 MB |
|---|---|---|
| empty objects (`{}`) | 1.9 | 7.5 |
| small named numbers | 2.0 | 8.4 |
| model calls of one short signed `thinking` block | 3.9 | 15.6 |
| records that each hold one made-up key | 12.4 | 52.0 |

**The time limit.** `nova redact` and `nova serve`'s redact route stop after 600 seconds by default
([`--time-limit`](cli-reference.md#nova-redact-capsule)) and then write nothing.

- **What 600 seconds covers**, extrapolated from the tables, not measured: on the VM about 370 MB of
  the slowest shape and 1 GB or more of the others; on the busy laptop about 95 MB of the slowest
  shape and 250 MB or more of the others.
- **How far past the limit a scan runs.** On a second VM of the same type, in `us-east-2`, 32 MB
  runs of each shape given 1 or 5 seconds ended at most half a second later:
  `python scripts/bench_redact.py --mb 32 --time-limit 1` (and `5`).
- **The `--max-diff-*` limits of `nova serve`** still refuse a run over a size before it is scanned
  ([the limits](api-reference.md#long-runs-paging-and-the-comparison-limits)).
- **Not measured:** how far past the limit a run of hundreds of MB without whitespace goes, and the
  time of the writes that follow a scan.

## 2. NovaSeal signing latency

**The question:** does sealing a capsule make the pipeline wait?

```bash
make benchmark
# or: uv run pytest tests/seal/test_benchmark.py --benchmark-json=seal.json
```

Over 100 rounds of `NovaSeal.seal()`:

| | ms |
|---|---|
| Min | 5.64 |
| **Median** | **6.86** |
| Mean | 7.50 |
| Max | 13.30 |
| Throughput | ~133 seals/sec |

**CI gate: median < 50 ms**, enforced on every pull request, plus a **non-blocking
p99 ≥ 200 ms tail alarm** (see [`slo.md`](slo.md)). The p99 used to be the gate; on
shared CI runners it is decided by scheduler stalls (3 of 55 runs carried a >200 ms
sample while their medians stayed under 10 ms), so it now warns instead of failing.

Each round times `NovaSeal.seal()` on a three-field manifest: one ECDSA P-256 DSSE
signature and one append to the Merkle log in SQLite, with no timestamp. It reads no
capsule file. Capture hashes the files when it writes their digests, before the seal,
and that part grows with their size. A timestamp authority or a remote key adds
network calls, which this does not measure.

## 3. Query engine — the measurement that changed a default

Worth including because it is the case where benchmarking **contradicted** the
design.

`nova query` shipped with DuckDB as the implicit default. Measuring it against
SQLite across 10 → 20,000 capsules found DuckDB **~20–25× slower**, at a flat
ratio — per-row index-build cost, not a crossover. Anyone installing the
`[query]`, `[scale]` or `[all]` extras was silently getting a 20× slower
`nova query` with no way to opt out.

The default is now SQLite. `NOVAFABRIC_QUERY_ENGINE=duckdb` opts back in.

A later pass moved the DuckDB index build to a columnar Arrow path — ~968 µs/row
to ~1.1 µs/row, and a build at n=5,000 from 5.14 s to 0.0125 s (411×). **The
default still did not change**, because the directory scan is 86–89% of total
time and the index build was never the bottleneck. Making the wrong thing 411×
faster changed nothing that a user can feel.

> **Reproducibility caveat.** Unlike the rest of this page, the query-engine
> figures in this section have no command you can re-run from the public
> repository: the crossover benchmark script is not published. They are
> recorded in the CHANGELOG entries that shipped each change. By this page's own
> rule, weigh them accordingly.

That is the whole reason this page exists.

## 4. Server event loop with a manifest at the read limit

Parsing YAML takes seconds for each MiB, so both servers parse a capsule manifest in a
thread. This measures what other requests still wait while one run with the largest
manifest a server reads (16 MiB, a sequence of one-character items) is read: the longest
time the event loop did not run a 10 ms timer.

| Request | Time of the request | Longest loop stall |
|---|---|---|
| `nova server` `GET /v0/capsules/{run_id}` | 11.2 s | 0.09 s |
| `nova serve` run detail | 11.7 s | 0.06 s |
| `nova serve` forensics timeline | 9.3 s | 0.05 s |
| `nova serve` run children | 8.9 s | 0.06 s |

One run on 2026-12-29, an AMD Ryzen 5 PRO 4650U (12 threads, 30 GiB) with other work on
the machine (load average 6 to 10). One run is one measurement, not a guarantee. To repeat
it (minutes, and some GiB of memory):

```bash
uv run pytest tests/bench/measure_manifest_stalls.py -s
```

---

## What we do *not* claim

- **No comparison benchmarks against other tools.** A benchmark you design
  against a competitor is a benchmark you win. If you want a comparison, run one
  on *your* workload; [the comparison page](comparison.md) says plainly where
  NovaFabric loses on capability.
- **No throughput claims at cluster scale.** The collector and node-spool tier is
  `experimental` and has not been measured at target scale. Saying otherwise
  would be exactly the overclaiming this project is supposed to make impossible.
- **These numbers are not a CI baseline.** A GitHub runner has far fewer cores;
  the same suite takes ~23 minutes there and under 4 locally. Do not use this
  page to diagnose a slow CI run.

## Reproducing all of it

```bash
git clone git@github.com:MSKazemi/novafabric.git
cd novafabric
uv sync --all-extras

make benchmark                  # seal latency, 100 rounds
uv run pytest tests/bench/test_capture_overhead_gate.py \
  --benchmark-json=capture.json  # capture overhead, 60 runs
```

Both write a JSON artifact you can diff against these figures (`make benchmark`
writes `.benchmark-results/seal_latency.json`). If
your numbers differ substantially and your hardware is comparable,
[that is a bug report we want](https://github.com/MSKazemi/novafabric/issues/new?template=bug_report.yml).
