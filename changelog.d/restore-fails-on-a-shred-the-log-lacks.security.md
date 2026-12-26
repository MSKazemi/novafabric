---
section: Security
---

- **`nova restore` fails when a later sweep shows that a key it would keep was destroyed** (experimental). This
  covers a later record of the same capsule, when the receipt it names is gone from its path or is inside the home
  being restored. The key is kept and the restore exits non-zero; the restore guide says how to decide about it.
  For a subject that a capsule's manifest names by id, a later sweep now records `already_shredded` instead of
  `no_dek`. Records already written stay as they are, and a `no_dek` record shows a restore nothing.
