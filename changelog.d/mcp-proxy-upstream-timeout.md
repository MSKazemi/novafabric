---
section: Fixed
---

- **`nova mcp-proxy` HTTP mode no longer cuts a tool call that is silent for 60 seconds.** The
  default limit on each upstream read is now one hour, the new `--upstream-timeout` option sets it,
  and connecting still gives up after at most 5 seconds per address. A call that the upstream never
  answers is now recorded after that longer limit, or when the proxy is stopped.
