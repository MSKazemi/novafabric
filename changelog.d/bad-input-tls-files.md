---
section: Fixed
---

- **`nova serve` and `nova server start` refuse TLS files they cannot load** (works today). A certificate or key that is
  unreadable, not PEM, encrypted, or not a pair gives one line and exit 2, before the token file is written. It used to
  be a traceback after the server had announced its address. `nova doctor --check-server` reports the same reasons.
