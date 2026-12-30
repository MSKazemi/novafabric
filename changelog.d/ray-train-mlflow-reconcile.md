---
section: Added
---

- **Ray Train: put MLflow receipts beside a run** (experimental). `reconcile_train_mlflow`
  matches saved link, publish and score receipts to the worker capsules of a run by their
  digest, and names model versions that differ between workers. It needs no `mlflow` install and
  asks no server.
