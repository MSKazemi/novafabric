---
section: Fixed
---

- **Re-checking a stored capsule's schemas stays within its 60 s limit, and no longer stalls
  `nova serve`.** Start-up of the checking process now counts against the limit, and a schema
  too deeply nested to send no longer restarts it. The forensic, dry-run, semantic and exact
  replay endpoints run the engine off the event loop, one replay at a time.
  `nova validate --schemas --write` keeps a stored verdict when its recheck does not finish.
