---
section: Fixed
---

- **`nova retention explain` no longer reports a WORM lock that has expired.** It showed the passed
  date as `WORM locked until`, so the capsule read as still kept. `worm_locked_until` is now `null`
  when no lock is active.
