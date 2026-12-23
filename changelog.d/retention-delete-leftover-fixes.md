---
section: Fixed
---

- **Delete leftovers are reported and skipped more precisely (experimental).** Only the store's
  own `.novafabric/deleting/` is left out of backups and scans, not the same names inside a
  capsule. A backup set names a failed delete's only copy that it does not carry. A sweep no
  longer reports a purge that another process is still running, advises `nova capsule delete`
  only where it can finish the leftover, and a store given as `.` keeps its `.deleting/`
  area outside itself.
