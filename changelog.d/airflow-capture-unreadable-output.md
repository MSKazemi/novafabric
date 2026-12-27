---
section: Fixed
---

- **Airflow `NovaCaptureOperator`: a capsule directory that cannot be read after the command ran no
  longer fails the task.** A stale mount, a permission change or a removed folder raised after a
  successful command, so a retry repeated its side effects. The task now follows the command's exit
  status, logs why, and references no capsule.
