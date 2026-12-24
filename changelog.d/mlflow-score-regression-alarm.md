---
section: Added
---

- **Saved MLflow score receipts can feed the regression alarm (experimental, Python only).**
  `novafabric.interop.mlflow_outcomes` turns them into pass, fail or unknown per run without
  contacting MLflow. A missing or unusable score is unknown and prevents a `no-regression` verdict.
  [MLflow](docs/integrations/mlflow.md#regression-alarm-over-saved-receipts).
