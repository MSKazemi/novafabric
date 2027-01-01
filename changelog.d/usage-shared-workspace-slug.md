---
section: Fixed
---
- **Organizations that share a workspace name are billed apart** (experimental). `nova server usage export`, `GET /v0/usage/export` and `GET /v0/usage` gave the usage of workspaces with the same slug as one total under one organization; each organization now has its own rows, also in finished months. Usage by an API key bound to such a slug counts for the organization its owner belongs to. Months whose ledger rows an earlier version already pruned stay as they were, and per-organization budgets still share one counter. The limit on the size of one answer or export now counts each organization's workspace separately.
