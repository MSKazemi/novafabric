---
section: Fixed
---

- **Waiting evidence exports no longer hold the capsule store's download slots**
  *(experimental)*. With the S3 capsule store, `POST /v0/evidence` copied each capsule before its
  turn to build, so a queue of exports could make other reads answer 503. It now copies when the
  build can start.
- **An export whose policy decision cannot be recorded answers 503 `audit_unavailable`**
  *(experimental)*, not 500. Nothing was exported before either.
