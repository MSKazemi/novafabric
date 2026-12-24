---
section: Added
---

- **The MCP evidence server names the sealed manifest it checked** (experimental). `verify_capsule` and
  `get_capsule_summary` return `sealed_manifest_digest`, the `capsule_id` the seal records, and
  `sealed_manifest_digest_status`, which says `not_sealed` (or why else there is no digest). It says
  `removal_not_checked` when there is no seal and the NovaSeal log that could show a removed one was not
  read, as with a log in Postgres. The fields are additive. See [the guide](docs/integrations/mcp-evidence-server.md#the-digest-to-quote).
