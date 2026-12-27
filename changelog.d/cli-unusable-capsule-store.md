---
section: Fixed
---

- **A capture folder that cannot be listed is refused, not reported as empty.** When the capture
  folder is a file, or you may not read it, `nova serve` and `nova server start` exit 2 before they
  start, and `nova server usage reconcile` exits 1 instead of measuring it as empty. A NUL byte in
  the server config `db_path` is refused with exit 2 instead of a traceback.
