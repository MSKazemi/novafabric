---
section: Added
---

- **Experimental: provenance receipt for MLflow scores.**
  `novafabric.interop.mlflow_scores.score_receipt` binds the scores of one MLflow trace to a capsule
  digest, marking what MLflow does not record as `unknown`; `check_score_receipt` reports them
  `stale` when they later change. Python API only; `mlflow` stays optional
  ([MLflow guide](docs/integrations/mlflow.md#score-provenance-receipts)).
