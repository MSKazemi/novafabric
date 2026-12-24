---
section: Added
---

- **The Airflow completeness gate can say that a retry may have reconnected to an earlier try's job
  (experimental).** With the task named in the new `Policy.may_reattach`, a try without a capsule is
  `may_have_reattached` and the verdict `UNKNOWN`, if another try of the same task instance has an
  accepted capsule. Without it the try is still `missing_capsule` and the verdict `FAIL`.
