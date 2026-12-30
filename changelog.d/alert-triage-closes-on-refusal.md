---
section: Fixed
---

- **Console: a refused alert feed closes the open triage panel** (experimental). When a refresh
  of Alerts is refused (HTTP 403), the rows were cleared but a triage panel opened from one of
  them stayed, with its subject, run link and incident button.
