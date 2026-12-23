---
section: Security
---

- **Holds and WORM locks beside the capsule store are found however the store path is written.**
  Before, retention, erasure and delete could miss them when the store was given as `.` or through a
  link followed by `..`. A store that is a link to storage that is away now counts as held,
  `nova restore` honours holds kept beside the store, and a registry is no longer skipped when it
  cannot be examined.
