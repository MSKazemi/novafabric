---
section: Fixed
---

- **An in-process capture no longer leaves the Merkle log's `-wal` file behind.** Sealing closed
  the log only when Python's garbage collector ran. `NovaSeal` now has `close()` and works as a
  context manager, and capture closes the log when the capsule is sealed or sealing fails.
