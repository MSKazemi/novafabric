---
section: Fixed
---

- **Console: Home no longer shows an earlier health or status as current while the server is
  unreachable.** The key store, OPA and NovaSeal marks stayed green after the server stopped.
  System Health now says that their state is unknown, the status line is marked "(last known)"
  with no green mark, and both are read again when the server is back, with the cost and
  evidence figures, which are marked the same way.
