---
section: Changed
---

- **A workspace-bound API key is limited to what belongs to its workspace (with `enforce_workspace_binding`).** It can upload capsules, read its own usage, manage the API keys and webhooks of its workspace and read that workspace. It is refused, with `workspace_binding_org_scope`, on stored data (capsule list, read, score and delete; assets, lineage, evidence, seals, replays, suggestions), on `/metrics` and on organization-wide administration, including workspace delete and membership grants. Jobs that need those must use an unbound key. A route added without a binding decision is refused. Off by default; unbound keys are unchanged.
