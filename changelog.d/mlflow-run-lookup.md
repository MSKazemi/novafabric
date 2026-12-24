---
section: Added
---

- **An MLflow run ID can be checked against a tracking server (experimental, Python API only).**
  `novafabric.adapters.mlflow.lookup_run` asks only the server you name and reports "not checked",
  missing, refused, timed out and unreachable as separate states. `mlflow` stays optional. See
  [MLflow](docs/integrations/mlflow.md#checking-that-a-run-id-exists).
