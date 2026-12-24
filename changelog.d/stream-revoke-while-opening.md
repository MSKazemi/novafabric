---
section: Fixed
---

- **`nova serve`: a token revoked while its stream is opening ends the stream at once.** A
  revocation that arrived after the token was checked but before the event stream or WebSocket began
  watching for one was noticed only at the next re-check (15 seconds by default, at most 30), and the
  stream could send data until then. It now asks again as it starts watching.
