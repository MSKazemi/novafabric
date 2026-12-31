---
section: Fixed
---

- **The Airflow OpenLineage correlation and MLflow join keep task-loop iterations apart**
  (experimental, `integrations/airflow`). Two iterations with the same try number were reported as
  conflicting tries. Each row now names its `iteration` and `trajectory`, `join_run` shows the
  tries of a reported iteration that left no receipt, and a correlation row names the capsule files
  whose lines the exporter could not read (`unread_files`).
