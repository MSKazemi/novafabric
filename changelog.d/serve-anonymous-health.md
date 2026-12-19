---
section: Security
---

- **`nova serve` tells a caller without a token less.** `GET /api/health` now answers only `ok`
  and `version` to such a caller; the database path, key store, OPA and NovaSeal fields need a
  token that can read. On a shared server (non-loopback `--host`, `--allowed-host` or OIDC),
  `GET /api/openapi.json` needs a token too. Send `Authorization: Bearer <token>` from scripts
  that read either. A monitor that only checks `ok` or the status code needs no change.
