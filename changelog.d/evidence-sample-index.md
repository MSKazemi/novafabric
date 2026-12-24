---
section: Added
---

- **`nova evidence sample-index` and `verify-sample` hand a sample of runs to a reviewer
  (experimental).** The index is a DSSE envelope listing every run ID in scope, the sample
  (by hand, or deterministic from a seed) and each sampled bundle's SHA-256. `verify-sample`
  checks it offline under a pinned public key and reports one status per run; anything but
  `VALID` fails. For each run with a bundle the index repeats when it ran, how it was captured and
  at which capture level, from its signed capsule, or `not recorded`. It is supporting evidence only, with no AIUC accreditation or endorsement.
