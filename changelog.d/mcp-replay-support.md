---
section: Added
---

- **The MCP evidence server reports a capsule's replay support (experimental).** The new read-only
  `replay_support` tool says, for each `nova replay` mode, whether an up-front refusal applies,
  cannot be decided, or none was found, with reason codes. It executes nothing and does not say a
  replay would succeed. It does not check tool-call schema drift, because it evaluates no schema a
  capsule supplies ([evidence server guide](docs/integrations/mcp-evidence-server.md)).
