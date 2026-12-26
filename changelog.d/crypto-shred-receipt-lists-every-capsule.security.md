---
section: Security
---

- **A crypto-shred receipt lists every capsule of the subject that was due with it** (experimental). A later
  `nova retention apply` records each of them `applied` (`already_shredded`) and names that receipt. When the
  audit log lacks the record of the shred itself, `nova restore` reads that receipt for each of them, at the path
  in the log or in the restored home, and destroys the key again when the receipt names a key of the restored
  store. After the home was moved, copy the receipts into the restored home first; the restore fails and says so
  until then. Before, a later sweep of any capsule but the
  first recorded `no_dek` or `skipped`, and a restore of an older backup could then bring the key back. Receipts
  written by v0.122.0 or earlier list the first capsule only: they prove nothing for the others, and a restore
  that has only such a record for one of them fails.
- **A restore that a legal hold stops names every hold.** When a record that no hold covered came after a held
  one, the refusal named none.
