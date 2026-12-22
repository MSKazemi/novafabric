---
section: Fixed
---

- **A server that keeps capsules in an object store (experimental) now refuses to create a second organization while it runs.** The "one organization only" rule was checked only at start-up, so `POST /v0/orgs` could add another organization to a running server whose capsule store is not partitioned by organization. It now answers `501 unsupported_with_object_store`. [Server deployment](docs/ops/server-deployment.md#s3-capsule-store-experimental).
