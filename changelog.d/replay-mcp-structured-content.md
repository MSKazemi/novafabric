---
section: Fixed
---
- Mocked replay now serves back the whole result of an MCP tool call recorded by
  the in-process hook, `structuredContent` included. The hook records the result
  as `nova mcp-proxy` does, through the same redaction. Capsules recorded
  earlier replay as before, with `content` and `isError` only.
