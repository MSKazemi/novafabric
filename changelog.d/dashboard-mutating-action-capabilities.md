---
section: Added
---

- **The dashboard API names six more capabilities (contract `1.9`)** (experimental): `admin_tokens`,
  `seal_bypass`, `erasure`, `registry_write`, `policy_actions` and `cost_analysis`. The dashboard
  disables the matching controls, with the reason, on a server that leaves a name out. Against an
  older server nothing changes, and the server still authorizes every request.
