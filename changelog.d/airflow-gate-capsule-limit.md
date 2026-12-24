---
section: Changed
---

- **The Airflow completeness gate checks at most 10,000 capsules in one call (experimental).** Each one
  costs up to two `nova` runs, and nothing limited their total. A DAG run with more gets the finding
  `capsule_limit_reached`, which says how many were left, and is never a `PASS`. Set another limit with
  `completeness.evaluate(..., max_capsules=...)`. `receipts.tries_in_order` and `iterations_in_order` no
  longer read a start time from a capsule outside the capsule root.
