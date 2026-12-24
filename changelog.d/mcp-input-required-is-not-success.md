---
section: Fixed
---

- **An MCP tool call the server answered `input_required` is no longer recorded as `success`.** The
  `mcp` client hook and `nova mcp-proxy` record it as `status: error` with `error.type:
  McpInputRequired`, keeping the answer; the retry is its own record. Failure counts, exports and
  dashboards count one non-success tool call for each such round: filter on `error.type` to tell
  them from failures. Existing capsules are not changed.
