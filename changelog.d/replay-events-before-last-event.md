---
section: Fixed
---

- **A replay's event stream no longer ends before its last event.** `GET /v0/replays/{replay_id}/events`
  could end with the final state while the last numbered event was not yet logged; reconnecting after the
  last id then answered 200 instead of 204.
