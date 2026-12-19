---
section: Fixed
---

- **A redaction proof the capsule's seal does not cover no longer counts.** `nova redaction-xray
  --capsule` does not report from it and says so instead. The export policy no longer sees such a proof as
  present (`redaction_proof_present: false`, new `redaction_proof_uncovered: true`). The
  built-in policy still accepts it under `--allow-unsafe-skips`; a custom policy that requires
  a proof now refuses that export.
