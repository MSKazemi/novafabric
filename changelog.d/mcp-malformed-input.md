---
section: Fixed
---

- **Malformed MCP input no longer costs a record, a request or a clear verdict (works today).**
  `nova mcp-proxy` records a call whose JSON-RPC `error` is not an object (stdio mode lost the
  record); in HTTP mode it forwards a request whose JSON Python cannot parse instead of dropping
  it, and notes a call it could not record. `nova mcp scan` and `risk-report` answer such a
  manifest with "Not scanned" and exit 2 instead of a traceback with exit 1, which `scan` also
  uses for findings. The evidence server (experimental) reports a malformed `list_capsules`
  cursor as `invalid_argument` instead of `internal_error`.
