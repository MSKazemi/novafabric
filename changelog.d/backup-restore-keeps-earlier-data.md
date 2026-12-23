---
section: Fixed
---

- **Two `nova restore --force` runs in the same second no longer overwrite the data the first one
  kept.** They shared one `.pre-restore-<timestamp>/` directory; a second restore now gets
  `.pre-restore-<timestamp>-02/`.
- **`nova backup create` copies the audit log under the log's lock**, so an entry being appended is
  in the set whole or not at all. A copy taken mid-append could make the restore of that set fail its
  hash-chain check. The lock is advisory and is not reliable on every network filesystem.
