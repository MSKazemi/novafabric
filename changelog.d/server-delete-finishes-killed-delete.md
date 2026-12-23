---
section: Fixed
---

- **The server can finish a capsule delete that was killed midway (works today).** The capsule's
  bytes stayed in the store's `.deleting` directory and `DELETE /v0/capsules/{run_id}` answered
  404, so only `nova capsule delete` could finish the erasure. Calling the route again now does,
  after the same hold, WORM, retention-prohibition and seal checks; a refused retry changes
  nothing (not on Windows or a filesystem without `flock`).
