---
section: Fixed
---

- **A `nova` that cannot be started no longer stops an Airflow task's command (experimental).**
  When `nova` is on disk but cannot be executed, as after its Python was removed,
  `NovaCaptureOperator` and the `airflow-dag` example now run the command uncaptured instead of
  raising. `integrations/airflow/MATRIX.md` lists what the operators were tested for, by which
  test or recorded run, and what is untested.
