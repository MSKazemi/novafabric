---
section: Fixed
---

- **`nova mcp-proxy` (stdio) no longer loses the open calls when the client stops it** (experimental).
  SIGINT, SIGTERM or SIGHUP used to end the proxy at once: a `tools/call` in flight left no record
  and the upstream server could be left running. The proxy now stops the server, records those
  calls as `NoResponse` and exits with 128 plus the signal number.
- **`nova mcp-proxy` (stdio) returns the upstream's exit code when the server exits first**
  (experimental). With the client's input still open it aborted with
  `Fatal Python error: _enter_buffered_busy`.
- **A client that stops reading no longer hangs `nova mcp-proxy`** (experimental). The proxy keeps
  reading and recording the server's answers. A reset client connection no longer records an
  answered call as unanswered.
- **The MCP evidence server no longer picks the one readable match when another scope cannot be
  examined** (experimental). Without `root` it now answers `capsule_unreadable` or
  `bundle_unreadable`, and naming `root` reads the one you mean.
