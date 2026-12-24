---
section: Fixed
---

- **A damaged leaf hash in a Merkle log is now reported instead of ending the check with an error**
  (works today, SQLite and Postgres). `nova seal log verify`, `GET /api/seal/log/verify` and the check
  after a restore answer that the log is inconsistent and that `entry N has an unreadable hash` when a
  stored hash is not 64 hex digits; the command used to stop with a traceback and the route with HTTP 500.
  `nova verify` and `nova ledger verify` report a failed log check. Sealing into such a log is refused,
  also when the hash is hex of the wrong length, which used to be accepted. `nova verify` names the
  damaged entry when it is the capsule's own, where it used to say that the log was rolled back or replaced.
- **A Merkle log entry body or tree head that is not text is reported the same way** (works today, SQLite
  and Postgres): `entry N has an unreadable body` and `the tree head of size N has an unreadable hash`,
  instead of a traceback or HTTP 500. The root is still computed, from the leaf hashes.
- **A log entry that cannot be read is no longer taken for an absent one.** When the entry of a run is
  damaged and its seal was removed, `nova verify`, `nova assure`, `nova forensics timeline` and
  `POST /api/runs/{run_id}/verify` say that the log could not be read in full, and the MCP evidence server
  answers `removal_not_checked`; a damaged entry that was still text used to read as "never sealed".
  `capsule_included` of `GET /api/seal/log/verify` is then `null`. They also say it for a log file that
  cannot be opened, and for a capsule whose `capsule.yaml` is missing or has no `run_id`.
