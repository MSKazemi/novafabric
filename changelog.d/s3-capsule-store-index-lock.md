---
section: Fixed
---

- **Two list requests at once no longer disturb each other on the experimental S3 capsule store.**
  While `GET /v0/capsules` filled its index, it kept the index database locked and read the bucket,
  so another list request could fail after 5 seconds. A slower request could also drop the row of a
  capsule stored meanwhile, which then stayed out of the list until the next request. The index is now
  committed after each capsule, and only rows whose capsule is really gone are removed.
