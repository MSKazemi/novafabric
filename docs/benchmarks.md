# Benchmarks

Every number here is reproducible with a command on this page. **If you cannot
re-run it, treat it as marketing, not measurement** — including these.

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

**Read this honestly.** This is the *fixed* cost of a capture: process setup,
hook installation, environment lock, redaction scan, and capsule write. It is
essentially constant, so it shrinks against a longer workload: 168.8 ms is under
half a percent of a 40-second agent run. It is measured inside a running Python
process, so it is **not** the cost of the `nova capture` command. That was
[2.3 to 2.7 seconds](#openai-compatible-and-gemini-sdk-calls-experimental) in the
measurement below, or 6 to 7 percent of the same 40 seconds. For a workload that
finishes in 10 ms, either one dominates. **NovaFabric is not built for capturing 10 ms workloads.**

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
  machine: an earlier test on a VM with 8 virtual CPUs found a mean of 4.56 seconds
  ([SLO catalog](slo.md)).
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
`nova capture` waits for git before it starts your command. This script times that step alone,
in throwaway repositories:

```bash
uv run python scripts/bench_git_context.py
```

Measured on 2026-12-24 with a development build of NovaFabric (commit `f69b56b5937`) on one
laptop: AMD Ryzen 5 PRO 4650U (12 threads), Linux 7.0.0, Python 3.12.3, git 2.43.0, ext4 on a local
NVMe disk. **The laptop was in use**, with a load average of 10 before and 9 after. Each row is 30
calls, except 3 for the last. Times are in milliseconds:

| Repository | Median | p95 | Max |
|---|---|---|---|
| Switch off, any of the sizes below | 0.004 or less | 0.005 or less | 0.012 |
| 100 files, nothing changed | 8.9 | 10.8 | 10.9 |
| 1,000 files, nothing changed | 11.2 | 15.0 | 18.1 |
| 10,000 files, nothing changed | 50.1 | 79.2 | 87.7 |
| 100 files, all with a new time | 10.2 | 12.2 | 12.7 |
| 1,000 files, all with a new time | 22.9 | 40.4 | 44.1 |
| 10,000 files, all with a new time | 158.7 | 203.7 | 206.8 |
| A git that never answers | 3005.2 | 3005.6 | 3005.6 |

- **The wait has a limit.** All git calls of one capture share 3 seconds. After that git is
  stopped, the capsule has no `git` object and your command starts. Stopping git can take up to
  another half second.
- **A new time with the same content** (for example after files are copied) makes git read every
  such file again, on every capture, because NovaFabric does not let git update its index.
- **Not measured:** a cold disk cache, a network file system, an idle machine, files larger than
  1 KiB, many untracked files, and larger repositories. Except for the idle machine, expect these to
  be slower, up to the limit.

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
- **There is no time limit.** `nova redact` and a local `nova serve` redact a run of any size.
  `nova serve` refuses a run over its
  [`--max-diff-*` limits](api-reference.md#long-runs-paging-and-the-comparison-limits), which a shared
  server has by default and a local one only when you set them.
- **Not measured:** an idle machine, runs over 8 MB, and large files in `outputs/`.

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

This is an ECDSA P-256 DSSE signature over a Merkle root, so it is dominated by hashing the capsule
rather than by the signature itself — expect it to scale with capsule size, not
with the number of files.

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
uv run pytest tests/bench/test_capture_overhead_gate.py   # capture overhead, 30 runs
```

Both write a `--benchmark-json` artifact you can diff against these figures. If
your numbers differ substantially and your hardware is comparable,
[that is a bug report we want](https://github.com/MSKazemi/novafabric/issues/new?template=bug_report.yml).
