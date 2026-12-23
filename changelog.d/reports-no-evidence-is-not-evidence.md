---
section: Fixed
---

- **An empty evidence stream is no longer reported as evidence.** Capture creates the streams
  empty for every run, yet the Art. 12 record-keeping report marked `traceability` and
  `input_output_records` `complete` for a run with no events; they, and the other rows read from
  the streams, are now `missing`. NIST AI RMF `MP-2.1` no longer reads an empty
  `tool-permission-events.jsonl` as `compliant`; it is `not_captured`.
- **A registry database that cannot be read is no longer an empty report.** The `policy-audit`,
  `eval-regression`, `seal-verification` and `release-comparison` reports of `nova serve` now
  answer `503` instead of returning no rows.
