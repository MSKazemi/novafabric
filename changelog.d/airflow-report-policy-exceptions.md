---
section: Added
---

- **The Airflow completeness report shows the policy's exceptions (experimental).** `may_skip` and
  `not_captured` are in the report and in `to_dict()`, so a reader of a `PASS` sees which tasks were
  allowed to leave no capsule.
