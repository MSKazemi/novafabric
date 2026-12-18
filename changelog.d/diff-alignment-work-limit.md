---
section: Changed
---

- **`nova diff` no longer takes quadratic time on two long runs that differ.** Aligning runs whose
  calls repeat a few names or requests, and differ by as little as one call, took about 7 s at 10,000
  tool calls and grew with the square of the count. The alignment now has a fixed work limit. Under it
  the pairing is the same as before. Over it, a single forward pass pairs the calls in about linear time,
  and the result is marked as approximate: which calls are paired, and the changed, added and removed
  counts, may differ from an exact alignment. The JSON report and `GET /api/diff` then carry
  `approximate_alignment` (the streams affected), the text and annotation output, a warning on stderr
  and the dashboard say so, and `--assert-no-regressions` still exits 1. Some long comparisons that
  were exact before are now approximate, for example 100,000 distinct model calls of which 1 in 100
  differ.
