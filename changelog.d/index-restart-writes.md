---
section: Fixed
---

- **Starting `nova serve` no longer locks the registry while it reads the store.** The
  start-up pass over the capsules replaced every row of the runs index, changed or not, so
  a capture, an import or a second command that writes the registry had to wait for the
  whole pass, or failed with "database is locked". A row is now written only when it
  differs from its capsule. Every manifest is still read, and a wrong row is still repaired.
