---
section: Fixed
---

- **Verifying a seal no longer creates or changes files beside the Merkle log.** With a
  `-wal` present, a read-only open created or rewrote `-shm`; the log is now read from a
  private temporary copy. `nova ledger verify --merkle-db` and the seal-log check of a
  restore open the log read-only instead of read-write.
