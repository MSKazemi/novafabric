---
section: Fixed
---

- **Two tenants that hold the same run each keep their signature in the metadata store.** The
  key of `signatures` was `(run_id, signature_hash)`, and the second tenant's row was dropped
  without a word. `tenant_id` is now in the key: migration `v006` on Postgres and `v002` on
  SQLite, or the next start. Every stored row is kept. Rows dropped earlier are not brought back.
