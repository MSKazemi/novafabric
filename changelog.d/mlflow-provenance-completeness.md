---
section: Added
---

- **A completeness grade for MLflow model versions (experimental).**
  `novafabric.interop.mlflow_registry.grade_registered_model` says whether a reference is
  `source_linked` or `version_only` and lists what is missing, always including the weight digest and
  evidence of execution. `attest_model_version` signs it as `provenanceCompleteness`, and
  `verify_model_version_attestation` refuses another grade or a list that leaves those two out.
