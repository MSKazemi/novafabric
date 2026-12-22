---
section: Added
---

- **Evidence export and seal verification now work when the server keeps capsules in an S3-compatible bucket (experimental).** Both read a temporary, checked copy of the capsule (every size, digest, the run id and the seal) that is removed when the request ends. An unreachable store answers `503`, a stored capsule that fails a check answers `500`, and no bundle is written; neither route ever reads a local directory that happens to hold the same run id. Replay, delete, score submission, registration suggestions and usage reports are still refused with `501`. [Server deployment](docs/ops/server-deployment.md#s3-capsule-store-experimental).
