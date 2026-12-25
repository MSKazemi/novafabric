---
section: Fixed
---
- **Dashboard actions that change something, and exports, now leave an audit record.** Knowledge graph changes, policy and Sigstore signing, ratchet setup and rotation, capsule migration and indexing, lineage import, cache and topology rebuilds and the compliance exports now write one record per call, also when refused or failed. `docs/dashboard.md` lists what is recorded and what is not. "Rebuild metadata DB" also refuses a target name that is not text (422) and records that refusal.
