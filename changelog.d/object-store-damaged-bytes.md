---
section: Fixed
---

- **Damaged stored bytes are no longer accepted as a capsule** (the GCS adapter is experimental).
  `nova export-blob` checks a blob that is already present and writes a damaged one again. The local
  WORM, S3 and GCS storage adapters raise `WormContentMismatchError` from `get()` when the bytes do
  not match their recorded sha256; `put()` of the local and GCS adapters raises
  `WormContentConflictError` for other bytes under an existing id. The object capsule store does not
  commit a capsule whose uploaded object is missing or altered, or whose `novaseal.json` is not a
  seal of the capsule.
