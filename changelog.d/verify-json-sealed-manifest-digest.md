---
section: Added
---

- **`nova verify --json` names the sealed manifest it checked** (experimental). For a capsule directory it
  returns `sealed_manifest_digest` and `sealed_manifest_digest_status`, the same fields the MCP evidence
  server returns, so the two answers can be matched. The fields are additive; the text report and the exit
  codes are unchanged. See [the reference](docs/cli-reference.md#nova-verify-capsule).
