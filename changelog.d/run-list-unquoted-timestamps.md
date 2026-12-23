---
section: Fixed
---

- **An unquoted timestamp in a `capsule.yaml` no longer breaks the run lists.** With no runs
  index, `/api/runs` answered 500 for such a capsule. In a store that also held quoted
  timestamps, `/api/runs/search`, `/api/stats` and the run-history, throughput, cost-burn and
  executive-summary reports did too. The lists and the index now hold these timestamps as ISO
  8601 text (`2026-01-03T23:00:00+00:00`). An existing index keeps its older form, with a space
  for the `T`, until its runs are indexed again.
