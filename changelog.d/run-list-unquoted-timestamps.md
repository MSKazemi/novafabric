---
section: Fixed
---

- **An unquoted timestamp in a `capsule.yaml` no longer breaks the run lists.** With no runs
  index, `/api/runs` answered 500 for such a capsule. In a store that also held quoted
  timestamps, `/api/runs/search`, `/api/stats` and the run-history, throughput, cost-burn and
  executive-summary reports did too. The lists and the index now hold these timestamps as ISO
  8601 text (`2026-01-03T23:00:00+00:00`).

  **Upgrade note**, only for capsules with unquoted timestamps: `nova serve` rewrites the index
  when it starts, so a page cursor still in use across this upgrade can skip runs from the same
  day, and so can a CSV export that is running while the index is rewritten. Start the listing or
  export again. A capsule indexed from outside the capsule directory keeps the older form until
  `nova ingest-capsule <path>` is run on it.
