---
section: Added
---

- **Experimental: send a run's calls to MLflow tracing.**
  `novafabric.interop.mlflow_otlp.export_to_mlflow` sends one capsule's call metadata, never its
  content, to the OTLP/HTTP endpoint and experiment you name. Nothing is sent unless you call it.
  Python API only; not yet tested against a running MLflow server
  ([MLflow guide](docs/integrations/mlflow.md#exporting-a-capsule-over-otlp)).
