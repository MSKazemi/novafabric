---
section: Fixed
---

- **The dashboard notices a run stream that stays open but stops delivering.** The server
  now sends a named `heartbeat` event on `GET /api/runs/stream` while it has no run to send
  (it was a comment, which a browser never reports). A dashboard that has seen one and then
  hears nothing for 45 seconds drops the connection, reconnects and reloads the Runs list,
  instead of showing "live" over stale data. A server without heartbeats is unaffected.
