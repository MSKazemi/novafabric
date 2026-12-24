---
section: Fixed
---

- **Mocked replay with the MCP Python SDK 2.x no longer lets a `tools/call` run live.** A call sent
  with `ClientSession.send_request`, below `call_tool`, was refused with the 1.x SDK, but with 2.x it
  reached the real tool, even in a strict replay, and was not counted. It is refused now, and so is one
  sent with the newer `ClientSession.request`. A JSON-RPC error recorded by `nova mcp-proxy` comes back as
  the `MCPError` of 2.x (it was a NovaFabric error, which `except MCPError` missed). A recorded result
  that the SDK cannot validate is served as the SDK's own result type, which the 2.x `Client` needs.
  `call_tool` itself was already captured and served. Tested with `mcp` 1.30.0, 2.0.1 and 2.4.1; see
  the [CLI reference](docs/cli-reference.md#nova-capture).
