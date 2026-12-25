---
section: Security
---

- **`nova restore` fails when a later sweep shows that a key it would keep was destroyed** (experimental). This
  covers a later record of the same capsule, when the receipt it names is gone from its path or is inside the home
  being restored. The key is kept and the restore exits non-zero; the restore guide says how to decide about it.
  For a subject that a capsule's manifest names by id, a later sweep of the capsule that a shred's receipt names
  now records `already_shredded` instead of `no_dek`. The other capsules of the same shred still record `no_dek`,
  as do records already written, and a `no_dek` record shows a restore nothing.
