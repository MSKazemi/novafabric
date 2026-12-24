---
section: Fixed
---

- **Deleting a capsule older than the ledger retention (3 months by default) is now metered.** The
  delete found no upload to reverse, so the capsule kept counting toward its workspace's quota. The
  server now keeps the workspace and size of a stored capsule when its ledger rows are pruned, in a
  new table, `usage_pruned_uploads`, created on first use. An upload recorded a second time after
  that is still counted once. Ledger rows pruned before this upgrade
  cannot be recovered: `nova server usage reconcile` reports deletes of those capsules as drift.
