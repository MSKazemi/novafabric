---
section: Changed
---

- **The MLflow feedback import, score receipts and run lookup refuse a Databricks address** (experimental),
  as publish, link, compare and the registry calls do: MLflow can send such a request with the Databricks
  SDK, which may follow redirects. `import_feedback`, `score_receipt` and `check_score_receipt` raise
  `MlflowLinkError`; `lookup_run` answers `unavailable`.
