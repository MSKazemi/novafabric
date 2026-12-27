---
section: Fixed
---

- **`nova mcp-proxy` HTTP mode no longer cuts a tool call that is silent for 60 seconds.** The
  default limit on each upstream read is now one hour, the new `--upstream-timeout` option sets it,
  and connecting still gives up after at most 5 seconds per address. Writing still gives up after at
  most 60 seconds. When the client closes its connection, the proxy now closes the upstream request
  too and records the call as `ClientDisconnected`, instead of holding both until the limit.
