---
section: Added
---

- **Read-only Airflow, MLflow and capsule join (experimental).**
  `novafabric_airflow.mlflow_join.join` reports, for each try of a task instance, whether the saved
  correlation receipts, MLflow link or publish receipts and the capsule on disk agree: `JOINED`,
  `UNKNOWN` or `CONFLICT`. A receipt that
  cannot be read withholds `JOINED`; a receipt directory that cannot be listed raises an error, here and
  in `lineage.correlate`. It works offline and has no `nova` command. See the
  [Airflow integration](integrations/airflow/README.md#join-to-mlflow-runs).
