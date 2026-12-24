---
section: Fixed
---

- **An MCP tool call answered with a `resultType` that NovaFabric does not know is no longer
  recorded as `success`.** MCP 2026-07-28 lets extensions add values and has a client treat one
  it does not recognise as invalid. The `mcp` client hook and `nova mcp-proxy` record such a
  call as `status: error` with `error.type: McpUnknownResultType`, keeping the answer; the proxy
  forwards the message unchanged and the capsule schema is unchanged. Mocked replay refuses the
  call under every policy, `--permissive` included, even if the SDK that captured it had
  returned the answer to the caller. An absent `resultType` still means complete. Existing
  capsules are not changed.
- **An MCP tool call answered with a task handle (`resultType: "task"`, the MCP Tasks extension)
  is recorded as unfinished**: `status: error` with `error.type: McpTaskCreated`, keeping the
  handle. The requests that later fetch the task's result are not recorded as tool calls. Mocked
  replay returns the handle when the installed SDK can represent it and raises otherwise.
