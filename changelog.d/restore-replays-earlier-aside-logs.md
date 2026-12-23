---
section: Fixed
---

- **A second `nova restore --force` no longer brings erased keys back.** The first restore moved the
  live audit log, the only record of an erasure made after the backup, under `.pre-restore-*/`; the
  next one did not read it and reported success. Every such log in the home is now replayed, and a
  broken chain in any of them fails the step. If you restored an older set twice into one home,
  restore again with this release.
