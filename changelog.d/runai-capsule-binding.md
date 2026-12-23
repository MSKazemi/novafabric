---
section: Added
---

- **A Run:ai statement can name a Run Capsule (experimental).** `nova evidence runai import
  --capsule DIR` adds the capsule's `run_id` and root to the signed statement, and
  `nova evidence runai verify` checks it against the capsule (`--capsule`) or an Evidence Bundle
  made from it (`--bundle`). The link between workload and capsule is the operator's statement.
  A bound statement verifies as `PASS` only with one of the two, and an older version reports it
  as `INVALID`. Statements made without `--capsule` are unchanged. Tested on synthetic data only.
