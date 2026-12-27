---
section: Fixed
---

- **A storage outage no longer dead-letters capsules that are waiting for a signature.** In the
  experimental object-store library, a store or network error during a WAL drain counted as a
  failed attempt, so after five drains the capsule was given up and stayed unlisted after recovery.
  Such errors no longer count. `ObjectCapsuleStore` can now count, list and requeue dead-lettered
  rows (`dead_lettered_count()`, `dead_lettered_entries()`, `requeue_dead_lettered()`), and
  `register_wal_signature_gauges` adds `nova_object_store_dead_lettered_signatures`. If an outage
  already dead-lettered rows, call `requeue_dead_lettered()` once.
