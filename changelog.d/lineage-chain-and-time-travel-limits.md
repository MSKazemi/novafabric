---
section: Fixed
---

- **Replay chain and time travel say when a limit cut them.** `nova lineage replay-chain` stopped
  at 100 steps and `time-travel` at 5000 edges without saying so. Both now warn on stderr, and the
  API routes add a `truncated` field.
- **`GET /api/lineage/time-travel/{ref}` honours `depth`.** It returned the one-hop answer at any
  depth. It now walks `depth` hops upstream and downstream; the default, 5, can therefore return
  more edges than before.
