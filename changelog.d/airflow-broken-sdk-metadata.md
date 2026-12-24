---
section: Fixed
---

- **The Airflow operators load when the Task SDK's metadata names no version (experimental).** They
  failed with a `TypeError`, so every DAG that uses them failed to import. They now log a warning, as
  for an untested version.
