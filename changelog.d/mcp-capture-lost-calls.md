---
section: Fixed
---

- **MCP tool calls sent as a JSON-RPC batch are recorded.** `nova mcp-proxy` (stdio and HTTP)
  forwarded a batch and recorded none of its calls; it now records one entry per `tools/call`.
- **A cancelled or timed-out MCP SDK tool call is recorded** as `error` with type `CancelledError`;
  before, the capsule had no entry for it.
- **`nova mcp-proxy` no longer loses a call when request ids collide.** `1` and `"1"` are different
  calls, and a call whose id the client reuses is recorded as `NoResponse`.
- **`nova mcp-proxy` and `nova api-proxy` answer 411 to a chunked request body** instead of forwarding
  an empty request in its place. Send `Content-Length`.
