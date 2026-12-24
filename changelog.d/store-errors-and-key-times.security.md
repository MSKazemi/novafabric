---
section: Security
---

- **An API key whose stored expiry cannot be read, or has no time zone, is refused with 401** (works today). `nova server`
  answered 503. Rotating such a key answers 422 and creates no new one. A stored time of last use that cannot be read no
  longer refuses the key; it is replaced.
