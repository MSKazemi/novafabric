---
section: Added
---

- **Experimental: the MLflow comparison states what each side can and cannot count.**
  `nova evidence completeness --coverage --mlflow-run` now lists, per source, the capture mode, the
  count that source states (`null` when it states none) and fixed limit codes, and marks every call
  count that may be short in `lower_bound`. The MLflow side always does, and the number of executions
  there is always `null`. States and exit codes are unchanged. The report's `schema_version` is
  `0.3.0`: a program that refuses unknown fields or versions needs updating.
