---
section: Fixed
---

- **A capsule claimed by two Airflow task instances is counted for neither (experimental).**
  `lineage.correlate` in `integrations/airflow/` detected this only between tries of one task, so
  the same capsule run could be `MATCHED`, and exported, for each of two tasks. Both are now
  `AMBIGUOUS`. Only receipts in the same `receipt_root` are compared.
