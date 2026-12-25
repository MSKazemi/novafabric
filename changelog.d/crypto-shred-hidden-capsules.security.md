---
section: Security
---

- **`nova retention apply` no longer destroys a key that a capsule it cannot look into may share** (experimental).
  A run directory the command may not enter, or a link to one that is missing, was left out of the inventory without
  a word. A crypto-shred of another capsule of the same subject then destroyed the key of both. Such a directory now
  counts as unreadable: the crypto-shred is `skipped` with `inventory_incomplete: <capsules>`, also in `plan`,
  `apply --dry-run` and `status`. `nova capsule delete` no longer calls a capsule it may not read "not found"; the
  answer depended on the Python version.
  The same now holds for a directory with a `redaction_manifest.json` but no capsule manifest, which a stopped capture
  leaves, and for a `redaction_manifest.json` without a list of entries or with an entry that is not marked `mask` and
  names no subject; these were read as "no subject".
  The skip reason and the note give the directories to look at. A stopped capture blocks until you move its directory
  away or delete it by hand; `nova capsule delete` refuses it.
