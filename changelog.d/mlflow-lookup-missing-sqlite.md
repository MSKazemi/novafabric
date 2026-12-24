---
section: Fixed
---

- **`lookup_run` no longer calls a run missing because its SQLite address is wrong (experimental).**
  For a `sqlite:///` tracking URI whose file does not exist, MLflow would create an empty store and
  then have no such run. `novafabric.adapters.mlflow.lookup_run` now answers `unavailable` and
  creates nothing. See [MLflow](docs/integrations/mlflow.md#checking-that-a-run-id-exists).
