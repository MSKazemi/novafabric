---
section: Fixed
---

- **One MLflow trace no longer passes several runs in a score window (experimental, Python only).**
  If the receipts put a trace under two capsule runs, both are unknown (`trace_reused`) unless they
  failed.
- **`score_receipt` can refuse old scores (experimental, Python only).** With `scored_after`, no receipt
  is made for a trace with a valid score created before that time or without a creation time.
- **A mocked canary says what it did not test (experimental).** `nova assure-canary record` with
  `replay_mode: mocked` says on stderr that a change in the model itself is not tested.
- **The MLflow guide says who pays for judges.** NovaFabric starts none; see
  [Judge cost](docs/integrations/mlflow.md#judge-cost).
