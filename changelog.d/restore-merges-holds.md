---
section: Fixed
---

- **`nova restore --force` no longer drops the set's legal holds, WORM locks or erasure
  requests when the home already has those files.** They were skipped whole and the restore
  reported success. They are now merged, and nothing in the home is weakened: a hold released
  after the backup stays released. Any other file of the set that differs from the home's,
  such as a retention policy or an erasure receipt, is still not overwritten, but the restore
  now fails with a `live-state` step that names it.
