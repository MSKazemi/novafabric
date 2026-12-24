---
section: Fixed
---

- **`nova energy attest` no longer gives an action without timing 0 J.** When other actions had a
  duration, an untimed one was recorded as `apportioned` 0 J. It now gets an even `1/n` share, its
  `attribution_basis` says so, and `started_at`/`finished_at` are read when there is no duration.
  Run `attest` again on an unsealed capsule to replace old receipts.
