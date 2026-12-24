---
section: Added
---

- **Join a whole Airflow DAG run to its capsules and MLflow runs (experimental).**
  `novafabric_airflow.mlflow_join.join_run` gives one row for every try of every task instance.
  With Airflow's own task list, a try that left no receipt is shown as `UNKNOWN`. When MLflow holds
  several runs for one capsule, the join is now a `CONFLICT` instead of naming the first one:
  `publish_run` receipts have the new optional field `matching_runs`, and an `already_published`
  receipt without it no longer joins by itself. See the
  [Airflow integration](integrations/airflow/README.md#join-to-mlflow-runs).
