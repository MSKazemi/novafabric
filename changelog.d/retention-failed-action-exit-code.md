---
section: Fixed
---

- **`nova retention apply` exits `1` when any action fails.** Only a failed purge did; a failed
  `expire-metadata`, `archive`, `anonymize` or `crypto-shred` action was recorded as `error` and
  the command exited `0`, so a scheduled run looked successful.
