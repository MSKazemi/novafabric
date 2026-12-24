---
section: Changed
---

- **The reports and the runs list read a large runs index from disk far less often.**
  The executive summary, throughput, cost burn, run history, `GET /api/runs` and
  `GET /api/runs/search` now read the index through a page cache of up to 16 MB, as the
  analytics summary already does. With SQLite's 2 MB default, an index whose rows are not
  stored in date order was read from disk about once per run. The answers are the same.
