---
section: Changed
---

- **The dashboard refuses a second metadata database rebuild while one runs.** `POST /api/admin/rebuild-metadata-db`
  answers `409` instead of waiting for the first one to end. A rebuild that never ends is cleared by restarting
  `nova serve`.
