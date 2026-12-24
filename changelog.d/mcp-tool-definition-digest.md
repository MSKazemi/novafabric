---
section: Added
---

- **An MCP tool call names the tool definition the server had offered (experimental).** The hook and
  `nova mcp-proxy` add `extensions["io.novafabric.mcp_tool_definition_digest"]`: a digest of the
  definition from the last `tools/list` before the call, or `"unknown"` when none offered the tool. A
  description or schema changed under the same name is now visible; its text is not stored. The
  server's name and version are also read from result `_meta` (MCP 2026-07-28, which has no
  handshake) and from an `mcp` 2.x session, where they read `"unknown"` before.
