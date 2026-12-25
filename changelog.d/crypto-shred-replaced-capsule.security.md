---
section: Security
---

- **`nova retention apply` notices a capsule that changes while the command runs** (experimental). Right before it destroys a
  subject's key it looked only for directories with a new name. A capture that finished meanwhile, or another capsule under a
  known name, could lose its key. A directory that was replaced, or had a file added, removed or replaced, is now read again,
  and a capsule that turns out to need the key keeps it.
  A file that is written in place, which leaves its directory as it was, is not noticed until the
  next run.
- **`nova restore` says when the text of a key that it destroyed again may still be in `dek.db`** (experimental), because another
  program began to read the file meanwhile: `key_text_may_remain` in the `restore.key_replay` audit entry, and a sentence in the
  `key-replay-record` step. Only a log line said so. See [what a restore does](docs/ops/backup-restore.md).
