---
section: Fixed
---

- **A damaged leaf hash in a Merkle log is now reported instead of ending the check with an error**
  (works today, SQLite and Postgres). `nova seal log verify`, `GET /api/seal/log/verify` and the check
  after a restore answer that the log is inconsistent and that `entry N has an unreadable hash` when a
  stored hash is not 64 hex digits; the command used to stop with a traceback and the route with HTTP 500.
  `nova verify` and `nova ledger verify` report a failed log check. Sealing into such a log is refused,
  also when the hash is hex of the wrong length, which used to be accepted.
