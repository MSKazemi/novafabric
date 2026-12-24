---
section: Added
---

- **`nova evidence completeness --coverage` can compare a capsule with an MLflow run (experimental).**
  `--mlflow-run ID --mlflow-uri URI` adds the capsule tags, outcome, git commit and the model and tool
  call counts of both sides to the report. A difference, a missing value and a side that could not be
  read are separate states, and no state means "complete". It only reads and needs the `mlflow`
  package. See the [CLI reference](docs/cli-reference.md#nova-evidence-experimental-v0500-adr-0087).
