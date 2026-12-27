---
section: Fixed
---

- **`nova mcp-proxy` HTTP mode no longer cuts a tool call that is silent for 60 seconds.** The
  default limit on each upstream read is now one hour, the new `--upstream-timeout` option sets it,
  and connecting still gives up after at most 5 seconds per address. Writing still gives up after at
  most 60 seconds, as does the answer to a notification. When a client that is owed a reply closes
  its connection, the proxy still sends its message upstream, then closes that request (about 2
  seconds at most) and records a `tools/call` as `ClientDisconnected`, instead of holding both until
  the limit. A client that half-closes (shuts down only its sending side) while it waits is cut the
  same way.
