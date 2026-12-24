---
section: Security
---

- **`nova redact` and `POST /api/runs/{run_id}/redact` follow legal holds and WORM locks**
  (experimental). They change a capsule in place, so they are now refused (exit 2, HTTP 409) while a
  legal hold is active in any registry, a WORM lock is on the run, or one of the two cannot be read,
  as the delete commands already were. Nothing is changed then, and no flag overrides it. Release
  the hold to redact.
