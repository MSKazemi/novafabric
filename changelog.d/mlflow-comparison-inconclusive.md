---
section: Fixed
---

- **The MLflow comparison no longer gives a verdict on a call count that may be short** (experimental).
  `nova evidence completeness --coverage --mlflow-run` and `compare_run` could report `same` or
  `different` for `model_calls` and `tool_calls` when the capsule showed that calls may be missing: no
  capture hook known to be active, a stream that may have a gap, a drop not known to be a loss, or an
  OTLP import with skipped spans. Such an item now has the new state `inconclusive` with a `reason`, and
  the comparison's `schema_version` is `0.2.0`. Code that switches on the state needs the new value, and
  many comparisons of imported capsules will now be `inconclusive`.
