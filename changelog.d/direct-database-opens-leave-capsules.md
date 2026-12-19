---
section: Fixed
---
- More database opens leave a sealed capsule as it is. Restore, backup, the metadata
  database rebuild and `nova db migrate-to-postgres` refuse a database path inside one.
  The policy routes, the alias listing and the reports read it without creating files
  beside it, and the usage export does not open it.
