---
section: Added
---

- **How to send MLflow traces to the OTLP endpoint (experimental).** `docs/integrations/mlflow.md`
  lists the variables, and tests check that spans without `gen_ai.*` attributes make no model
  call. The test payloads are written by hand from the MLflow 3.19.0 source, not recorded; no export
  from a running MLflow has been tested.
