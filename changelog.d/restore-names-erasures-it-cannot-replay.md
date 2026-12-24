---
section: Fixed
---

- **`nova restore` no longer brings back an erased subject's key without saying so (experimental).**
  A completed PII erasure whose audit entry has no key fingerprint, or that only the erasure queue
  recorded, was counted at most, and the restore reported success. The new `erasure-record-check`
  step destroys the key again when a queue receipt named by a verified audit entry proves which key
  it was. Otherwise the restore fails and names the erasure. A legal hold still wins, and a key made
  after the erasure is kept. If you restore a set older than such an erasure, expect the failure and
  run `nova pii erase` again for the subject. `nova capsule delete` is still undone by a restore.
- **A repeated dashboard erasure request now records the fingerprint of the key the first one
  destroyed**, so a restore can match it.
