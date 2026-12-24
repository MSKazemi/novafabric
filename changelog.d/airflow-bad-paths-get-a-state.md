---
section: Fixed
---

- **Airflow: a capsule path that cannot be a path gets a state instead of an exception** (experimental).
  On Python 3.12 one receipt whose path is a loop of symbolic links stopped the completeness gate, the
  lineage and the MLflow join for the whole DAG run; it is now `capsule_unavailable` or `UNKNOWN` for
  its own try. `evidence.check` answers `INVALID` or `MISSING` for a loop, a NUL or a name that is too
  long. Nothing passed before that is refused now.
