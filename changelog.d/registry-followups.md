---
section: Fixed
---

- **An approved promotion no longer gets stuck when execution fails unexpectedly.** If
  `nova promote approve` records the approval and then fails for any reason before the asset
  moves, the proposal returns to `open` and can be approved again.
- **`nova suggest-register` no longer overwrites a draft you have edited.** It keeps the file
  and, when registering, uses it. Drafts written by an earlier version are also kept.
- **A refused version number is no longer reported as "already registered"** by
  `nova suggest-register` or the dashboard's register-from-YAML action; both now show why it
  was refused, and `suggest-register` counts it as failed.
- **A promotion or rollback is refused if the asset's evaluations change while its gates run,**
  and a single-actor promotion into a protected stage is refused if the asset is unregistered
  and registered again meanwhile.
