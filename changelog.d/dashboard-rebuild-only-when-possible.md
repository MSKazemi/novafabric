---
section: Fixed
---

- **The Storage tab offers "Rebuild metadata DB" only when the server can do it.** In local mode the button was
  always there and the server always refused it. Now the button needs a store that `NOVA_OCS_BACKEND` and the
  `NOVA_S3_*` settings can open, and its dialog names the kind of store it reads. Without one, the tab says why
  and gives the `nova rebuild-metadata-db --backend <kind>` command to copy. `GET /api/storage/stats` has a new
  field for this, `rebuild_source`, with a yes or no and the backend kind only. The rebuild route still makes its
  own check.
