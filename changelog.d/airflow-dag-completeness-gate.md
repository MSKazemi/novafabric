---
section: Added
---

- **A completeness gate for a whole Airflow DAG run (experimental).** `completeness.evaluate` in
  `integrations/airflow/` compares an expected set you supply, the task states you read from the
  scheduler and the capsules behind the correlation receipts, and answers `PASS`, `FAIL` or
  `UNKNOWN` with reasons. A missing or unreadable capsule, a withheld try or an unexpected child is
  never `PASS`; `require_pass` blocks the step that calls it. Python API only; capture still does
  not fail a task.
  A capsule counts only from its own try's directory under the capsule root, the layout the
  capture operator writes.
