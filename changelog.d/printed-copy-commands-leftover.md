---
section: Fixed
---

- **More printed commands can be pasted as they are.** The `nova backup verify` line after
  `nova backup create` is quoted and not folded, and the `nova capsule delete` line that
  `nova retention apply` prints for an unfinished delete runs also for a run id that starts with `-`.
  The `nova pii erase` line in restore messages quotes the `<subject>` gap.
