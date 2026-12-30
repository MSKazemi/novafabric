---
section: Fixed
---

- **Console: diagnostics and storage figures say what they are worth** (experimental). The Admin
  tab's `nova doctor` result shows no green row once the server was unreachable, until it is run
  again. That result and the WORM setup check now say that they have nothing to open and what was
  read. Storage marks the collector's figures as stale when its report is old, and "age unknown"
  when the age cannot be told.
