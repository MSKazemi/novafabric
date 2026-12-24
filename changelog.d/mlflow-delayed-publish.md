---
section: Added
---

- **Experimental: publish offline runs to MLflow later.**
  `novafabric.interop.mlflow_sync.publish_run` takes a finished capsule, for example from an
  air-gapped HPC job, and on your request creates one MLflow run tagged with identifiers and the
  capsule digest only. Publishing again creates nothing, and a lock file beside the capsule stops
  two publishers creating two runs where the filesystem enforces `flock` between them. Python API only; `mlflow` stays optional
  ([MLflow guide](docs/integrations/mlflow.md)).
