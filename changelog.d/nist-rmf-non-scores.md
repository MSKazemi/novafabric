---
section: Fixed
---

- **The NIST AI RMF report no longer passes a metric on a value that is not a measurement.** A
  `regression_detected` that is not `true`/`false`, and an eval score or coverage fraction outside
  0 to 1 (a count, a percentage, `Infinity`, a boolean), are now listed in `missing_evidence`.
  An eval file with metrics on another scale must report them from 0 to 1.
