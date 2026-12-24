---
section: Added
---

- **An MLflow model version can be attested against a capsule, sealed or not (experimental, Python API only).**
  `novafabric.interop.mlflow_registry_attest` reads one numbered registry version and signs a
  detached in-toto statement about the capsule digest, which is checked offline. The statement names the
  registry that answered; a redirect is refused. It does not show that the run used that model. See
  [MLflow registered models](docs/integrations/mlflow-registry.md#signing-a-statement).
