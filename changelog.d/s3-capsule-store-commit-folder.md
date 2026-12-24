---
section: Fixed
---

- **A damaged commit in the experimental S3 capsule store is reported as damage.** A commit object that
  names a file but not its folder gave `503 capsule_store_unavailable`, which asks the client to retry.
  It is now `500 capsule_integrity_failed`, and the list shows the capsule as `unreadable`.
