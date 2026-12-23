---
section: Added
---

- **Experimental: attest an MLflow model version against a capsule.**
  `novafabric.interop.mlflow_registry.attest_model_version` reads one numbered registry version and
  signs a detached in-toto statement about the capsule digest; `verify_model_version_attestation`
  checks it offline. It does not show that the run used that model. Python API only; `mlflow` stays
  optional ([MLflow guide](docs/integrations/mlflow.md#attesting-a-registry-model-version)).
