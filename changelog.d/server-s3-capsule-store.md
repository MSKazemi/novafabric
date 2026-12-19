---
section: Added
---

- **The API server can keep capsules in an S3-compatible bucket (experimental, opt-in).**
  `capsule_store.backend: s3` stores sealed capsules as content-addressed objects with a
  create-once commit, and serves upload, get and list from the bucket with size, digest and
  seal checks. An unreachable store answers 503 and nothing falls back to local disk. Delete,
  scores, replay, evidence export, seal verification and usage reports answer 501 in this mode.
  The default stays the filesystem, and no dependency is added.
