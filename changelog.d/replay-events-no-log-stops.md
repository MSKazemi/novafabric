---
section: Fixed
---

- **A standard event-stream client no longer reconnects forever to an ended replay.** After a server
  restart, or on another worker process, `GET /v0/replays/{replay_id}/events` sent the final event
  with no `id`, so it never answered 204. The final event now has the `id` `end`, and a client that
  sends it back is answered 204. A client that compares every `id` as a number must allow for `end`.
