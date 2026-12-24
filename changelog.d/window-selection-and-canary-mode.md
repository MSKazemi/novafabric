---
section: Added
---

- **A score window says how its runs were chosen (experimental, Python only).** `score_window` takes
  the caller's selection rule, the number of candidates and the reasons for leaving runs out, and
  counts runs that were scored but not listed. `window_alarm` repeats this in `population`
  ([MLflow](docs/integrations/mlflow.md#regression-alarm-over-saved-receipts)).
- **A canary replay in a mode that ran nothing is never a pass (experimental).**
  `nova assure-canary record` accepts an optional `replay_mode` and exits `2` for any mode but
  `mocked`. In a score window, the capsule of such a replay is unknown.
