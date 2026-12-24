---
section: Added
---

- **An MCP tool call names the tool definition the server had offered (experimental).** The hook and
  `nova mcp-proxy` add `extensions["io.novafabric.mcp_tool_definition_digest"]`: a digest of the
  definition from the last `tools/list` before the call, or `"unknown"` when it is not certain which
  one applied. Only the tool that is called is digested, on a worker thread, so a long list does not
  delay the workload, and waiting for the digest (50 ms at most) does not hold up the event loop.
  A description or schema changed under the same name is now visible; its text is not stored. The server's name and version are also read from result `_meta` (MCP 2026-07-28,
  which has no handshake) and from an `mcp` 2.x session, where they read `"unknown"` before; each,
  like the protocol version, is cut at 256 characters and then ends in `…`. `nova
  diff` says when the definition of a tool both runs called differs, or is not known
  (`tool_definitions` in `json`); this is information and changes no count, verdict or exit code.
