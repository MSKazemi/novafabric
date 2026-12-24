---
section: Added
---

- **Join a whole Airflow DAG run to its capsules and MLflow runs (experimental).**
  `novafabric_airflow.mlflow_join.join_run` gives one row for every try of every task instance. With
  Airflow's own task list, a try that left no receipt is shown as `UNKNOWN`; for a run with a
  task loop `missing_tries_checked` is false. When MLflow holds
  several runs for one capsule, the join is a `CONFLICT`. See the [Airflow
  integration](integrations/airflow/README.md#join-to-mlflow-runs).
