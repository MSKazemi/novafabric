---
section: Fixed
---

- **A storage outage no longer dead-letters capsules that are waiting for a signature.** In the
  experimental object-store library, a store or network error during a WAL drain counted as a
  failed attempt, so after five drains the capsule was given up and stayed unlisted after recovery.
  Errors of the storage client, the network, local files and the WAL database no longer count,
  except those that say the object or its wrapped data key is missing or damaged
  ([which errors count](docs/ops/monitoring.md#8-object-store-capsules-waiting-for-a-signature-experimental)).
  `ObjectCapsuleStore` can now count, list and requeue dead-lettered rows
  (`dead_lettered_count()`, `dead_lettered_entries()`, `requeue_dead_lettered()`), and
  `register_wal_signature_gauges` adds `nova_object_store_dead_lettered_signatures`. If an outage
  already dead-lettered rows, call `requeue_dead_lettered()` once.
- **Rows that keep failing no longer hold back the rows behind them**, a drain that cannot write
  the WAL stops without committing, and a row's NovaSeal signature is saved and used again, while
  the signing certificate and Merkle log still match it, instead of being made again. The WAL gains
  two columns, added when it is opened.
