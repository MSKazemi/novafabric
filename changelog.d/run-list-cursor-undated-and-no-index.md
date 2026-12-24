---
section: Fixed
---

- **Paging the run lists of `nova serve` with `next_cursor` reaches every run.** On
  `/api/runs` and `/api/runs/search`, a page ending in a run with no `created_at` had no
  `next_cursor`, so the runs after it could not be listed that way. With no runs index,
  `/api/runs` ignored `cursor` and returned the first page again. `/api/runs/search` without
  an index could repeat one page for ever where two capsules claim one run id, and answered
  500 to some cursors. Both routes now page in the same order with and without the index.
  Cursors issued before still work. With no index, `/api/runs` now orders runs that share a
  timestamp by run id, newest id first, as the index does.
