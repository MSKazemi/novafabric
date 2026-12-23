---
section: Fixed
---

- **Re-checking a stored capsule's schemas stays within its 60 s limit, and no longer stalls
  `nova serve`.** Start-up of the checking process and the reading of schema files now count
  against the limit, each schema is normally read once per capsule, and a schema too deeply
  nested to send no longer restarts the process. The forensic, dry-run, semantic and exact
  replay endpoints run the engine off the event loop, at most four replays at once.
  `nova validate --schemas --write` keeps a stored verdict, with its errors, when the recheck
  cannot decide it (the schema cannot be resolved, or the check does not finish).
