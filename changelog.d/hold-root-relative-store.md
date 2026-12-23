---
section: Security
---

- **Holds and WORM locks beside the capsule store are found however the store path is written.**
  Before, retention, erasure and delete could miss them when the store was given as `.` or through a
  link followed by `..`.
