---
section: Added
---

- **Dashboard write controls follow the connected credential's scope (experimental).** Changing an
  incident's status, flushing the JWKS cache, and the write controls in Holds, Seal, Evidence,
  Storage, Infra, KG, Registry, Dashboards, the evidence cart, Eval, Governance, Compliance and Lineage listed in
  `docs/dashboard.md` are disabled when the server says the credential lacks the scope, and name the
  scope needed. `GET /api/version` gains an optional `access` block (`held_scope`, `refused`). The
  server still authorizes every request; with a server that does not send it, controls stay enabled.
- **The Incidents tab says what its list covers (experimental).** It shows the request it made, when,
  and the time range the listed incidents span.
