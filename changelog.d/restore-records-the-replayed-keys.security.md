---
section: Security
---

- **`nova restore` records in the audit log which keys it destroyed again and which it kept** (experimental). It gave
  numbers in its output only. Each key that a crypto-shred or an erasure on record names, and that the set brought back,
  now has a `restore.key_replay` entry with the outcome, the reason and the fingerprint of the key, never the subject.
  A log that does not take an entry fails the restore. See
  [what a restore does](docs/ops/backup-restore.md).
- **A key that a restore destroys again no longer stays in the write-ahead log of `dek.db`** when another program has
  that file open and is not reading it. The old text stayed until that program closed it. A copy that an earlier change
  made without `secure_delete` left in the file's free space is not covered.
