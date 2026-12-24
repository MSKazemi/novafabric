---
section: Fixed
---

- **An MCP tool call answered with an unrecognised `resultType` is no longer recorded as
  `success`.** MCP 2026-07-28 says such an answer is invalid. The `mcp` client hook and
  `nova mcp-proxy` record it as `status: error` with `error.type: McpUnknownResultType`,
  keeping the answer; the proxy forwards the message unchanged and the capsule schema is
  unchanged. Mocked replay refuses such a call under every policy, `--permissive` included,
  even if the SDK that captured it had returned the answer to the caller. An absent
  `resultType` still means complete. Existing capsules are not changed.
