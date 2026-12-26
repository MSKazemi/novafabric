---
section: Fixed
---

- **Retention no longer writes through a linked expiry marker.** A capsule whose `retention-expired.json` is a link
  now counts as expired, and `nova retention apply` does not write through it. A `bindings:` value that is not a
  list is reported as a malformed retention binding instead of ending in a traceback.
