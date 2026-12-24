---
section: Security
---

- **The project's maskers now apply to replay capsules, `nova experiment run` capsules and `novacap`
  runs.** Only `nova capture` read `.novafabric/masking.yaml`. Upgrade step: a config or masker that
  cannot be loaded now stops these commands with exit 2 before the workload starts; a masked output
  is not compared by replay (`not_compared`) and not scored by an experiment. Framework adapters,
  the `@agent` decorator and OTLP ingest still run no maskers.
- **Loading and running maskers takes no code from the capsule being replayed.** A masking config or
  masker module inside the capsule refuses the replay. This does not protect the project's masking
  files from the replayed command itself, which can change them without `--hermetic`.
- **A dangling or unreadable `.novafabric` or `masking.yaml` now stops `nova capture`** with exit 2
  before the workload starts. Upgrade step: fix or remove the link, or restore read access.
- **A failed masking step, or a masker that exits, no longer leaves unmasked files.** `nova capture`
  and `nova experiment run` kept them with only the built-in secret rules applied (releases v0.59.0
  to v0.122.0); they are now replaced by a `withheld — masking failed` line and listed in
  `redaction-proof.json`. Upgrade step: inspect capsules whose `masker_errors` names
  `novafabric.masking.pipeline`, and runs whose capture log says `masking pipeline failed`.
- **A re-run or a recovery that could not mask says so.** `nova diagnose --intervene` answers
  `INCONCLUSIVE`, and `nova doctor --recover` withholds files when it cannot apply the masking
  config.
