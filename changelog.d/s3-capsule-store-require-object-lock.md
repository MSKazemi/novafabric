---
section: Added
---

- **The S3 capsule store (experimental) can now insist on Object Lock.** With `capsule_store.require_object_lock: true` the server refuses to start unless the bucket has a COMPLIANCE default retention, and answers `503` instead of `201` for a capsule whose files or commit object do not read back with COMPLIANCE retention that has not ended. The server sets no lock itself; the bucket's default retention does. [Server deployment](docs/ops/server-deployment.md#s3-capsule-store-experimental).
