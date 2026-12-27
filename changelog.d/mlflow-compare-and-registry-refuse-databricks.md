---
section: Security
---

- **Comparing a run and the MLflow model registry calls refuse a Databricks address.** MLflow can
  send those requests with the Databricks SDK, which follows redirects although these functions
  say that none is followed. `compare_run` (`nova evidence completeness --mlflow-run`),
  `read_registered_model`, `check_registered_model` and `attest_model_version` now raise
  `MlflowLinkError` for a `databricks` URI or a client of one, as `publish_run` and `link_run`
  already did.
