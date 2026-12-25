---
section: Security
---

- **A damaged row in `dek.db` is not taken for an erased key, and its content is not in the error** (experimental). `nova
  pii erase` and the erasure queue showed a stored key that is not UTF-8 text in their error. A row whose subject cannot
  be read counted as no key at all: a capsule that names its subject by id was recorded `applied` (`no_dek`), and a
  repeated erasure request `COMPLETED`. A `crypto-shred` is now recorded `error` while there is such a row, and an erasure
  that finds no key for its subject fails. `nova pii status` says `unknown`. Erasures of subjects whose key can be read go on.
- **`nova restore` destroys the erased keys that it can read, and then fails the step for a damaged row**
  (experimental). It stopped at the row, or passed without a word.
  [How to repair the row](docs/ops/backup-restore.md#a-key-that-cannot-be-read).
- **An erasure says when keys stay that may be the same subject's** (experimental). `nova pii erase`, both REST erasures, the
  receipt and the audit entry give the number of keys in `dek.db` whose subject cannot be read (`unreadable_keys`).
  `nova retention plan` and `apply --dry-run` say when such a row will stop `apply`.
