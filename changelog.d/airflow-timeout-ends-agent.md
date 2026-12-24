---
section: Fixed
---

- **An Airflow task that times out now ends its agent and keeps the capsule (experimental).**
  `NovaCaptureOperator` and the `airflow-dag` example killed `nova` with SIGKILL when the
  `execution_timeout` was reached: the agent ran on with nobody watching and no capsule was
  written. They now send SIGTERM and wait, so the agent stops and its capsule is finished. The
  operator also records the capsule's reference and receipt, and has an `on_kill` that does the
  same for a task that is killed.
