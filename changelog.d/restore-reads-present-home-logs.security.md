---
section: Security
---

- **`nova restore` also reads the audit logs that earlier `--force` restores moved aside in the
  present home** (the one `NOVAFABRIC_HOME` names). Before, restoring an older set over that home
  and then a later set into another home could bring back a destroyed key, or a purged capsule, and
  report success. A home that cannot be listed now refuses the restore before anything is changed.
  A log moved into a third home is still not read
  ([backup and restore](docs/ops/backup-restore.md) says what to copy).
- **A restore that stops at an error after it began to move or write files now reports it**, says not to use the
  home, puts the carried legal holds back and replays the shreds it can. A failed restore raises the
  `ops.backup.failed` alert. A missing `pg_restore` is refused before anything is written.
- **Recovery advice was corrected.** When a key store or the erasure queue cannot be read, the
  report no longer also advises naming another `NOVAFABRIC_HOME` for a missing receipt. An empty
  `erasure.db` gets its own steps, with a command printed on one line so that it can be pasted.
