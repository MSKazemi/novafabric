---
section: Fixed
---

- **An MCP tool call the server answered `input_required` is no longer recorded as
  `success`.** Under MCP 2026-07-28 Multi Round-Trip Requests such a round has not run the
  tool to completion. The `mcp` client hook and `nova mcp-proxy` now record it as
  `status: error` with `error.type: McpInputRequired`, keeping the answer; the retry is its
  own record. The capsule schema is unchanged. Failure counts, exports and dashboards
  count one non-success tool call for each such round, also when the retry succeeds; filter
  on `error.type` to tell them from failures. Mocked replay returns the recorded answer
  when the installed SDK has `InputRequiredResult` and raises otherwise. Existing capsules
  are not changed.
