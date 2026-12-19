---
section: Fixed
---

- **Verifying a seal no longer writes to the Merkle log or creates files beside it.** With a
  `-wal` present, a read-only open created or rewrote `-shm`; such a log is now read from a
  private temporary copy of one committed state, and an idle log in place. A process appending
  during verification can no longer make it report an inconsistent log or a database error. `nova seal verify` (and
  the server's seal verify routes) no longer add the promotion-policy table to the log, and
  `nova ledger verify --merkle-db` and the seal-log check of a restore open the log read-only
  instead of read-write.
