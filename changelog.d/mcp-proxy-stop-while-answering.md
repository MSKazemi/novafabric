---
section: Fixed
---

- **`nova mcp-proxy` no longer records an answered call as `NoResponse` when it is stopped.** In HTTP mode, a SIGTERM,
  SIGINT or SIGHUP right after the client got a streamed answer could record the call as an error without a response.
  A stop now waits up to half a second for the piece being passed on, and passes on nothing after the call is recorded.
