---
section: Security
---

- **`nova pii erase`, the REST erasure routes and the erasure queue note an erasure in `dek.db` as they destroy the key**
  (experimental), as a retention sweep does. The note goes when the `erasure.request` audit entry is written. When the
  command is cut off or the log takes no entry, the next erasure or `nova retention apply` writes it, and `nova restore`
  reads the note until then. When `dek.db` is locked right after the note of a removed row is written, the result says
  that the copy stayed (`key_copies_may_remain`) and the command does not fail.
- **The receipt and the audit entry name every destroyed key** (experimental): further keys of the subject, from copies in
  `dek-row-backups/`, are in the new optional field `other_dek_fingerprints`, which `nova restore` and
  `nova pii dek-rows` read.
  See [`nova pii erase`](docs/cli-reference.md#nova-pii-erase-subject_id).
