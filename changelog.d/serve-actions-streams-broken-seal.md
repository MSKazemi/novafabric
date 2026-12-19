---
section: Fixed
---

- **Signing now refuses a capsule whose seal does not verify, and the remaining reads say so.**
  `POST /api/seal/sigstore/sign` answers 409 and signs nothing, as the export routes do.
  Distributed validation, the live run stream, the topology seed and stream, and the server's
  `POST /v0/capsules` (which still stores the capsule) and `GET /v0/capsules/{run_id}` flag it.
  All response fields are additive.
