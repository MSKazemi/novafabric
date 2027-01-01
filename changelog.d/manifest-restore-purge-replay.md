---
section: Security
---

- **A manifest-only `nova restore` no longer brings back the index rows of purged runs.** It now
  removes from the restored `registry.db` the rows of capsules that a retention purge erased after the
  set was taken, as a local restore does. Before, their run list, search and lineage entries returned
  and the restore reported success. If you restored a manifest-only set after a purge, restore it
  again or delete those runs' rows. `nova-metadata-rebuild.db` still lists what the bucket holds.
