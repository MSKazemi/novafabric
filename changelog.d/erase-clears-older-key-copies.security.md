---
section: Security
---

- **An erasure also removes older copies of the key from `dek.db`** (experimental). When a row of that file had been changed
  by a program that does not clear what it replaces, the old text could stay in the free space of the file after `nova pii
  erase` reported the key as destroyed. `nova pii erase`, both REST erasures, `crypto-shred` and the key replay of `nova restore`
  now rewrite the file first. If that is not possible (the file is in use, the disk is full), the key is kept, the erasure
  fails and can be repeated. The next erasure that destroys a key, of any subject, also clears what an earlier one left; to do it at once, see
  [the steps for `dek.db`](docs/ops/backup-restore.md#delete-the-row-of-an-erased-key).
