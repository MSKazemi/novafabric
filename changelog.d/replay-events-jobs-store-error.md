---
section: Fixed
---

- **A replay event stream of `nova server` now ends when the jobs database cannot be read while it
  is open**, and the server logs a warning. Before, the error broke the connection from inside the
  stream. Reconnect with `Last-Event-ID` to continue.
