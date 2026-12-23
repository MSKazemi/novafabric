---
section: Fixed
---

- **The asset registry keeps label history and dependency edges consistent.** Concurrent
  `nova label set` calls on one label now record the version each move actually replaced in
  `previous_version`. `nova register` writes the asset, its history row and its `depends_on`
  lineage edges in one transaction, so a failure leaves nothing behind and the command can be run
  again.
