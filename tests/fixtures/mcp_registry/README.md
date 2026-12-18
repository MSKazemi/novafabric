# Vendored MCP Registry `server.json` schema

`server.schema.2025-12-11.json` is an unmodified copy of
<https://static.modelcontextprotocol.io/schemas/2025-12-11/server.schema.json>, fetched on
2026-12-18, so that `tests/docs/test_mcp_registry_draft.py` can validate the metadata draft
offline. It is part of the [MCP Registry](https://github.com/modelcontextprotocol/registry).
`LICENSE.upstream` is that repository's `LICENSE` file, unmodified (Apache-2.0 and MIT).

To move to a newer schema, replace the copy, and update the digest and the schema URL in the
test and in `integrations/mcp-registry/server.json`.
