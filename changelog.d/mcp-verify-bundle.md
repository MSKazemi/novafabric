---
section: Added
---

- **The MCP evidence server can verify an Evidence Bundle (experimental).** The new read-only
  `verify_bundle` tool checks one `.zip` that sits directly in a scope directory, offline, with
  the recipe `nova verify` uses, and applies the operator's evidence trust list when one is
  configured. It takes a file name, never a path, follows no link and returns no bundle content
  ([evidence server guide](docs/integrations/mcp-evidence-server.md)).
