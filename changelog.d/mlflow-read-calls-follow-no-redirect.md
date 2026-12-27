---
section: Security
---

- **The MLflow run lookup, feedback import and score receipts follow no redirect** (experimental), as
  publish, link, compare and the registry calls already do. Where a server or proxy answers with a
  redirect, `lookup_run` now reports `unavailable`, and `import_feedback`, `score_receipt` and
  `check_score_receipt` raise `MlflowLinkError`. Give the final address as `tracking_uri`.
