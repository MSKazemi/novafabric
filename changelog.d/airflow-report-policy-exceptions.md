---
section: Added
---

- **The Airflow completeness report shows the policy's exceptions (experimental).** `may_skip` and
  `not_captured` are in the report and in `to_dict()`, so a reader of a `PASS` sees which tasks were
  allowed to leave no capsule. `to_dict()` writes at most 500 findings and 500 capsules and counts the rest.
