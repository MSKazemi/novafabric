---
section: Fixed
---

- **`GET /api/seal/log/verify` no longer says where the server keeps its seal log.** The 404 for a missing log read
  "No NovaSeal Merkle log at <path>"; it now says "at the configured location" and the path is in the server log.
