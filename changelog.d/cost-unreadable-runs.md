---
section: Fixed
---

- **A cost total no longer leaves out a run whose model calls cannot be read without saying so.**
  `GET /api/cost/report` (from the capsules) adds `unreadable_runs` and marks the total a lower
  bound, or states no cost when nothing else is priced; `nova session show` marks the total
  `incomplete` and adds `cost_unreadable_members`; ClickHouse ingest logs the run as failed
  instead of as having no calls. `nova cost report` (ClickHouse) still does not say a run is
  missing.
