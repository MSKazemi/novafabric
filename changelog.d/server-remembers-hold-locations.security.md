---
section: Security
---

- **`nova server` keeps refusing deletes while hold storage it has seen is away.** The single and
  bulk delete routes now share one memory of the hold, WORM and retention-policy locations for as
  long as the server runs, as `nova serve` already did. A location seen at the start or at an
  earlier delete that is gone refuses with `legal_hold_active` until it is back. If you moved or
  removed such a location on purpose, restart the server. A restarted server, and each worker
  process, knows only what it saw itself: mount the hold storage before you start it.
