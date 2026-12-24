---
section: Fixed
---

- **Two tenants that hold the same run each keep their signature in the metadata store.** The
  key of `signatures` was `(run_id, signature_hash)`, and the second tenant's row was dropped
  without a word. `tenant_id` is now in the key: migration `v006` on Postgres and `v002` on
  SQLite, or the next start. Every stored row is kept. Rows dropped earlier are not brought back.
  A row with no `tenant_id` stops the migration, the start and `nova db migrate-to-postgres`, which
  say how many there are and change nothing. **Stop servers on v0.122.0 before you start this
  release:** they cannot store signatures in the re-keyed Postgres table.
