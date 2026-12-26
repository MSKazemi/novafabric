---
section: Added
---

- **Reports over scores now say when a single number hides a disagreement or an import
  (experimental).** `nova drift collect`, `nova trend --metric score:<name>`,
  `nova diff --significance` and the `nova promote` significance gate over `--scores-file` note
  scores of one name that differ on the same subject, and human scores imported from another tool.
  The note goes to stderr, or to the trend report's `warnings`; no number, exit code or `drift
  collect` document changes. The query index is rebuilt once after the upgrade.
  `novafabric.interop.mlflow_feedback.reviewer_role_matches` checks a claimed reviewer role against
  an imported score without naming the reviewer. Tried with synthetic feedback and a stand-in
  MLflow client only. See [MLflow](docs/integrations/mlflow.md#importing-human-feedback).
