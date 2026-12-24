---
section: Fixed
---

- **Downgrading the metadata store past `v004` no longer drops a tenant's run.** When two tenants
  held the same run with the same start time, one row was deleted without a word. The downgrade now
  stops and names the run, and nothing is changed.
