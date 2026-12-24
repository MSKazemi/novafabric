---
section: Security
---

- **`nova retention apply` no longer destroys a key that a capsule it cannot look into may share** (experimental).
  A run directory the command may not enter, or a link to one that is missing, was left out of the inventory without
  a word. A crypto-shred of another capsule of the same subject then destroyed the key of both. Such a directory now
  counts as unreadable: the crypto-shred is `skipped` with `inventory_incomplete: <capsules>`, also in `plan`,
  `apply --dry-run` and `status`. `nova capsule delete` no longer calls a capsule it may not read "not found"; the
  answer depended on the Python version.
