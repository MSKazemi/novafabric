---
section: Added
---

- **How to send MLflow traces to the OTLP endpoint (experimental).** `docs/integrations/mlflow.md`
  lists the variables, and tests check that spans without `gen_ai.*` attributes make no model
  call. The test payloads were recorded from the exporter of MLflow 3.19.0.
