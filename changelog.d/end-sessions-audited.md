---
section: Security
---
- `nova serve --end-sessions` now writes a `session.end_all` record to the dashboard audit log,
  with the number of tokens it revoked. Before, it left no record.
