---
section: Added
---

- **MLflow human feedback can be imported into a capsule's scores (experimental, Python API only).**
  `novafabric.interop.mlflow_feedback.import_feedback` reads one trace and records each human
  feedback in `scores.jsonl`, with keyed digests of the reviewer, text values and rationale unless
  the capture level stores payloads. Importing again records changes and withdrawals without
  altering earlier lines. Earlier releases cannot read the scores of such a capsule. See
  [MLflow](docs/integrations/mlflow.md#importing-human-feedback).
