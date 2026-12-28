---
section: Fixed
---

- **`novacap`, and `nova capture` with a daemon running, print the capture result again.** A
  delegated run printed neither the capsule path and run id nor the warnings and errors of a
  capture, such as `Capsule not written` or `Capsule not sealed`. It now prints what
  `nova capture --no-daemon` prints.
