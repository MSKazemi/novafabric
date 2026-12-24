---
section: Fixed
---

- **The `airflow-dag` example's gate accepts only the capsule of its own attempt (experimental).**
  `nova_task.check` accepted any valid capsule under the capsule root, also one from another DAG run,
  task or try. It is now `INVALID` unless it is in the directory made for that attempt, as
  `NovaVerifyOperator` already required. If you copied the helper: `Outcome.reference` takes the
  attempt, and `check` takes that reference and the capture task's `dag_id`, `dag_run_id`, `task_id`
  and `map_index`. The README now says what this check cannot show.
