---
section: Fixed
---

- **Replays of one recording no longer count as separate passes in a score window (experimental,
  Python only).** A mocked replay serves the recorded responses, yet twenty replays of one run read as
  `no-regression`. Listed runs that hold the same recording are now unknown (`recording_reused`) unless
  they failed. See [one recording stands for one pass](docs/integrations/mlflow.md#regression-alarm-over-saved-receipts).
