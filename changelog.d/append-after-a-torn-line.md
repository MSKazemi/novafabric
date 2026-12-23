---
section: Fixed
---

- **A record written after an interrupted append is no longer lost.** When a process was killed in the middle of
  writing a line to the dashboard audit log, a legal-hold ledger or the knowledge-graph write-ahead log, the next
  record was joined to the partial line and readers skipped both. The new record now starts on its own line; the
  partial line stays as it was. A hold ledger still treats the partial line as an active hold.
