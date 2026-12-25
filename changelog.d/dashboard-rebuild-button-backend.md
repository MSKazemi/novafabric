---
section: Fixed
---

- **The Storage tab's "Rebuild metadata DB" button works.** It names no object-store backend, so the server
  always took `local` and refused. `POST /api/admin/rebuild-metadata-db` now uses `NOVA_OCS_BACKEND` when the
  request names none, as `nova rebuild-metadata-db` does; set it (and the backend's own variables) for
  `nova serve`.
