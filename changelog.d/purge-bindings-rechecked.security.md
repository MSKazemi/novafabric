---
section: Security
---

- **`nova retention apply` no longer purges or expires a capsule after the retention policy changed while it was
  running.** A binding added during the run, or while the confirmation prompt waited, was not read again, so one
  with `legal_hold: true` did not hold the item. Now every purge and expiry that is left is skipped
  (`retention_policy_changed`, or `retention_policy_unavailable` when a copy can no longer be read). A capsule
  that no longer reads as it did when the plan was made, or cannot be read, is skipped too (`no_longer_due`).
  Run the command again to plan with things as they are.
