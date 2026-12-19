---
section: Changed
---

- **The scale guide now carries measured time and memory for the diff's call aligner at 1,000, 10,000
  and 100,000 calls, before and after the work limit.** On two runs that differ by one dropped call,
  the exact matcher took 5.7 s at 10,000 calls and about 13 minutes at 100,000 (measured, no longer
  extrapolated); the bounded aligner takes 0.1 s and 1.1 s, marked `approximate_alignment`, and its
  memory grows in proportion to the number of calls (58 MB of peak resident growth at 100,000). The
  alignment itself is unchanged. `scripts/bench_diff_scale.py` gained `--aligner-only`, `--exact` and
  `--trace-memory` to repeat the measurement; they are for operators and need no new dependency.
