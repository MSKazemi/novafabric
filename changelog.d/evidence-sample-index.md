---
section: Added
---

- **`nova evidence sample-index` and `verify-sample` hand a sample of runs to a reviewer
  (experimental).** The index is a DSSE envelope listing every run ID in scope, the sample
  (by hand, or deterministic from a seed) and each sampled bundle's SHA-256. `verify-sample`
  checks it offline under a pinned public key and reports one status per run; anything but
  `VALID` fails. It is supporting evidence only, with no AIUC accreditation or endorsement.
