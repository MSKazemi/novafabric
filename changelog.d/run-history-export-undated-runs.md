---
section: Fixed
---

- **The run-history report ends when runs have no `created_at`.** With the runs index, a page
  ending in such a run was followed by undated runs already returned, over and over: the CSV
  export of `/api/reports/run-history` streamed for ever, and following the JSON `next_cursor`
  never finished. The export now also fails, rather than repeat rows, if a page does not move
  past the one before it.
