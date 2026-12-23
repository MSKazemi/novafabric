---
section: Fixed
---

- **`novafabric server` keeps answering other requests while a replay event stream reads the
  jobs database.** The stream read it on the event loop every 100 ms, so a locked or slow
  database stalled the whole server.
