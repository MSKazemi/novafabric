---
section: Added
---

- **An MCP tool call names the tool definition the server had offered (experimental).** The hook and
  `nova mcp-proxy` add `extensions["io.novafabric.mcp_tool_definition_digest"]`: a digest of the
  definition from the last `tools/list` before the call, or `"unknown"`. A description or schema
  changed under the same name is now visible; its text is not stored. `nova diff` says when the
  definition of a tool both runs called differs; this changes no count, verdict or exit code.
