---
section: Fixed
---

- **A directory at the place of the NovaSeal log is no longer passed over in silence (works today).** For a
  capsule without a seal, `nova verify`, `nova assure`, `nova forensics timeline` and
  `POST /api/runs/{run_id}/verify` now say that a removed seal cannot be ruled out, as they already did for a
  log in Postgres, a damaged log file and one this user may not read. `nova verify --json`
  has `removed_seal_not_checked` in this case too. Verdicts and exit codes are unchanged.
