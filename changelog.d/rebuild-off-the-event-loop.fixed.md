---
section: Fixed
---

- **A metadata rebuild no longer holds the other requests of `nova serve`** (works today).
  `POST /api/admin/rebuild-metadata-db` reads the object store in a thread. Two rebuilds still run one after the other.
