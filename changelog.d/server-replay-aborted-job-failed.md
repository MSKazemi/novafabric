---
section: Fixed
---

- **An aborted server replay is now a failed job.** `GET /v0/replays/{id}` answered `completed`
  with no error for a replay that was refused (for example where bubblewrap cannot start, or for
  a capsule whose seal does not verify). It now answers `failed` with the reason in `error`, and
  the event stream ends with `failed` instead of `completed`. A replay that ran and reports
  `failure` still reads `completed`.
