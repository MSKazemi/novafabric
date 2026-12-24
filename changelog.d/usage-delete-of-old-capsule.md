---
section: Fixed
---

- **Deleting a capsule older than the ledger retention (3 months by default) is now metered.** The
  delete found no upload to reverse, so the capsule kept counting toward its workspace's quota. The
  server now keeps the run id, workspace and size of a capsule when its ledger rows are pruned, in a
  new table, `usage_pruned_uploads`, created on first use. An upload recorded a second time after
  that is still counted once. An upload and its delete now leave the quota figure together: before,
  the upload left first (after 24 months by default) and the figure fell below what is stored.
  Ledger rows pruned before this upgrade cannot be recovered: `nova server usage reconcile` reports
  deletes of those capsules as drift.
