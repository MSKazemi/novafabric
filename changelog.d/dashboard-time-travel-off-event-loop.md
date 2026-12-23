---
section: Fixed
---

- **A deep lineage time-travel query no longer stalls the dashboard server (works today).**
  `GET /api/lineage/time-travel/{ref}` now runs in a worker thread, so other requests are
  answered while it runs.
