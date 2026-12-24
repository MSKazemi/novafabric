---
section: Fixed
---

- **`nova db upgrade --backend postgres` no longer loses a run registered while it rebuilds
  `runs`.** Migrations `v002` and `v004` copy the table and drop the old one; a run committed in
  between was dropped with it, and the upgrade reported success. They now block writers of `runs`
  for the length of the rebuild. Reads continue until the old table is dropped.
