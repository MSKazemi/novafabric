---
section: Fixed
---

- **An unquoted timestamp in a `capsule.yaml` no longer breaks the run lists.** With no runs index,
  `/api/runs` answered 500 for such a capsule, and some searches and reports did too. **Upgrade
  note**, only for capsules with unquoted timestamps: `nova serve` rewrites the index when it
  starts, so start a paged listing or a CSV export that was running across the upgrade again. A
  capsule indexed from outside the capsule directory keeps the older form until `nova ingest-capsule
  <path>`.
