---
section: Fixed
---

- **`nova verify` says when it could not look for a removed seal.** With the NovaSeal log in
  Postgres the check was skipped in silence, and a capsule whose seal had been removed was called
  "not sealed with NovaSeal". `nova verify`, `nova assure`, `nova forensics timeline` and
  `POST /api/runs/{run_id}/verify` now say that the log was not checked. Exit codes are the same.
