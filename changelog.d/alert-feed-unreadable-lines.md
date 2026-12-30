---
section: Fixed
---

- **Alerts: skipped log lines are said** (experimental). A line of the audit or events log that
  cannot be parsed may have been an alert. `GET /api/alerts/recent` now counts these lines in
  `unreadable_lines`, the Alerts tab and the recorded drift alerts read as partial, and the alert
  digest report says it in its notes. The server
  logs one warning for each log and read, with the count, not one warning for each line.
