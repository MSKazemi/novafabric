---
section: Fixed
---

- **`nova mcp-proxy` HTTP mode no longer cuts a tool call that is silent for 60 seconds.** The
  default limit on each upstream read is now one hour, the new `--upstream-timeout` option sets it,
  and connecting still gives up after at most 5 seconds per address. Writing still gives up after at
  most 60 seconds, as does the answer to a notification. On Linux, when a client closes (or
  half-closes) its connection during an SSE reply, the proxy now closes that upstream request and
  records a `tools/call` without its response as `ClientDisconnected`. A request is not closed
  before the upstream's response headers arrive, so a silent non-streaming call is still held until
  the upstream answers, the limit passes or the proxy is stopped. An upstream that sends the headers
  of a stream before it has read the request can lose the message of a client that has left.
