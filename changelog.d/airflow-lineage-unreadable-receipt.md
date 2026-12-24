---
section: Fixed
---

- **Airflow OpenLineage correlation: an unreadable receipt withholds every match (experimental).**
  `lineage.correlate` in `integrations/airflow/` reported `MATCHED`, with events, while the store held
  a file that cannot be read as a receipt and might contradict it. Such a row is now `UNKNOWN` with
  the new field `reason` set to `unreadable_receipt`, as in the completeness gate and the MLflow join.
