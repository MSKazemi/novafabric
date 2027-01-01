---
section: Fixed
---

- **A PDF report export no longer stalls `nova serve` while it is drawn** *(experimental)*.
  `GET /api/reports/{report_id}/export?format=pdf` renders in a worker thread, one at a time, so
  other requests are answered meanwhile.
