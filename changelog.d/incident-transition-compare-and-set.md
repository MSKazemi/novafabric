---
section: Fixed
---

- **Two people can no longer silently overwrite each other's incident transition.** A transition
  is written only over the record it was read from, and the dashboard sends the status it showed.
  **API change:** a refused `POST /api/incidents/{id}/transition` now answers 409 (stale or
  disallowed move) or 404 (unknown incident) instead of HTTP 200 with `ok: false`. Incident
  history entries now record the actor.
