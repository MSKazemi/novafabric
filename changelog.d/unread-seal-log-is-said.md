---
section: Fixed
---

- **A NovaSeal log that cannot be opened or read is no longer passed over in silence (works today).** For a
  capsule without a seal, `nova verify`, `nova assure`, `nova forensics timeline` and
  `POST /api/runs/{run_id}/verify` said that a removed seal cannot be ruled out only when the log is in
  Postgres. They now say it also for a damaged log file or one this user may not read. `nova verify --json`
  has `removed_seal_not_checked` in these cases too. Verdicts and exit codes are unchanged.
