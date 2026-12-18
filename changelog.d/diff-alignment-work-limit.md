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
  and the dashboard say so. An approximate comparison that lists a difference still makes
  `--assert-no-regressions` exit 1; one that lists none is reported as incomplete and exits 2.
  The JSON report and `GET /api/diff` gain `complete`, always present: `false` exactly when the
  comparison establishes no verdict, so that `has_changes: false` is not read as proof that the runs
  agree. The dashboard shows such a comparison as incomplete, including one whose content could not
  be compared. Some long comparisons that
  were exact before are now approximate, for example 100,000 distinct model calls of which 1 in 100
  differ.
