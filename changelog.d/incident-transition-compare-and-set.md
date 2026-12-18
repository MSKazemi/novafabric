---
section: Changed
---

- **A refused incident transition is now an HTTP error, and concurrent transitions no longer
  overwrite each other.** `POST /api/incidents/{id}/transition` writes only over the record it
  read, and history entries record the actor. Clients that read `ok: false` from an incident
  transition now get 409 (stale or disallowed move) or 404 (unknown incident); send
  `from_status` to be protected against stale updates.
