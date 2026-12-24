---
section: Added
---

- **`POST /api/runs/{run_id}/verify` names the sealed manifest it checked** (experimental). The answer has
  `sealed_manifest_digest` and `sealed_manifest_digest_status`, the same fields as `nova verify --json` and
  the MCP evidence server, also for a capsule without a seal. The fields are additive. See
  [the API reference](docs/api-reference.md).
