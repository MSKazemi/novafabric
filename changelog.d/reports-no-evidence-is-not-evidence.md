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
- **Six months of retention are six calendar months.** The PII erasure gate counted them as
  180 days, which could destroy a key up to four days early. The Art. 12 report now reports a
  declared retention below 184 days as `partial` (it accepted 183).
- **Release comparison returns results.** It selected on a column the registry never had, so it
  was always empty. Eval runs now record the NovaFabric version; a version with no results is a
  `404`, and a row without a score says `evaluated: false`. Results recorded earlier carry no
  version and cannot be compared.
- **Capsule compare of an unknown run is a `404`**, not two blank runs with nothing `changed`.
