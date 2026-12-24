---
section: Added
---

- **A capsule imported from an MLflow trace names that trace (experimental).** OTLP trace ingest keeps
  MLflow's trace id, and the experiment id if the export states one, in each call record's
  `extensions["io.novafabric.mlflow"]`. Before, nothing led from the capsule back to the trace, or showed
  that two capsules hold the same one. The guide has a script that
  [lists the capsules of each trace](docs/integrations/mlflow.md#which-trace-a-capsule-came-from).
