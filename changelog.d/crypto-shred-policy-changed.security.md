---
section: Security
---

- **`nova retention apply` no longer destroys a key after the retention policy changed while it was running**
  (experimental). A binding added or changed during the run, such as a legal hold or a longer window for another
  capsule of the subject, was not read again before the key was destroyed. Now every key that is left is kept
  (`skipped`, `retention_policy_changed`, or `retention_policy_unavailable` when a copy can no longer be read);
  run the command again to plan with the policy as it is.
