---
section: Fixed
---

- **A capsule whose manifest holds half a surrogate pair can be read from the server.** The
  upload and `GET /v0/capsules/{run_id}` answers carry U+FFFD in its place. The stored file
  is not changed.
