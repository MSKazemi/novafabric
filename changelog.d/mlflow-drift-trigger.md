---
section: Added
---

- **A drift trigger over saved MLflow score receipts (experimental).** `evaluate_trigger` in
  `novafabric.interop.mlflow_trigger` reads score receipts, their capsules and a pinned baseline,
  and returns `quiet`, `triggered` or `insufficient_evidence` with its reasons, its coverage, what
  it checked and what it did not and, when triggered, the checks you may run. It starts nothing: no replay,
  no background loop, no paid call. Score receipts are now `schema_version` 0.2.0 and keep the
  creation and last update time MLflow reports for each score; 0.1.0 receipts still load, and an
  older NovaFabric does not read 0.2.0. There is no CLI command for the trigger yet.
