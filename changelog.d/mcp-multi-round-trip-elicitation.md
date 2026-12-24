---
section: Fixed
---

- **MCP 2026-07-28 input requests now get elicitation records.** The `mcp` client hook and `nova
  mcp-proxy` record one for each entry of `inputRequests` and `inputResponses`, with its round and
  exchange id. They are not counted as tool calls.
- **What a person types into an MCP elicitation is no longer stored.** Each input keeps its key and
  `action`, and the rest reads `(withheld)`. `nova mcp-proxy` up to v0.122.0 stored the retry
  request as sent, under secret redaction only. Existing capsules are not rewritten: check them
  before sharing if a proxied server asked for secrets.
