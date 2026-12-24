---
section: Fixed
---

- **`GET /v0/seal/policy` and `POST /v0/seal/{capsule_id}/verify` answer 422, not 500, when the NovaSeal log is in
  Postgres** (works today). The promotion policy is stored in the SQLite log file only, so with a Postgres address in
  `NOVAFABRIC_SEAL_DB_PATH` or `merkle_db` there is none to read. Both routes of `nova server` now answer the fixed text
  they have for a configuration that cannot be used, and the reason is in the server log without the password. The
  dashboard contract also names this 422 for `GET /api/policy/list` and `POST /api/policy/sign` of `nova serve`, which
  already answered it.
