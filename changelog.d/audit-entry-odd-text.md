---
section: Fixed
---

- **A change no longer goes without its audit entry because of odd text.** A run id, a file name or a store path
  that UTF-8 cannot hold made the audit entry fail after `nova redact`, `nova capsule delete` or
  `nova doctor --recover` had already changed the capsule, and recovery stopped before the next one. The entry
  now holds such text escaped (`\udcff`). If an entry still cannot be written after the change, the command
  prints it as JSON and exits 1, and recovery goes on to the other capsules.
