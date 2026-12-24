---
section: Added
---

- **MLflow human feedback can be imported into a capsule's scores (experimental, Python API only).**
  `novafabric.interop.mlflow_feedback.import_feedback` reads one trace and records each human feedback
  in `scores.jsonl`, keeping keyed digests of the reviewer, text values and rationale unless the
  capture level stores payloads. A reviewer role in the assessment metadata is recorded the same way,
  and importing again records a feedback deleted or invalidated in MLflow as a withdrawal, and a value
  or role changed there as a correction, without changing earlier lines. Feedback of model judges and
  code is imported only with `sources=`. See [MLflow](docs/integrations/mlflow.md#importing-human-feedback).
  A capsule whose `scores.jsonl` carries `reviewer_role`, `external_ref` or `withdrawn` needs this
  version or newer to read its scores: earlier releases reject the new fields.
