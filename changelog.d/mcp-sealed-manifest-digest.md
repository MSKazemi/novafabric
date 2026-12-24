---
section: Added
---

- **The MCP evidence server names the sealed manifest it checked** (experimental). `verify_capsule` and
  `get_capsule_summary` return `sealed_manifest_digest`, the `capsule_id` the seal records, and
  `sealed_manifest_digest_status`, which says `not_sealed` (or why else there is no digest). The fields are
  additive. See [the guide](docs/integrations/mcp-evidence-server.md#the-digest-to-quote).
