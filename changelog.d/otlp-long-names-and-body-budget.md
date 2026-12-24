---
section: Security
---

- **OTLP requests with very long or very many names no longer slow `nova serve` down**
  (experimental). A name over 4,096 characters is replaced by `[withheld: N characters]`, the names
  of one request are searched for secrets up to 131,072 characters in total, and `names_withheld` in
  the answer says how many were withheld. A trace request is decoded in a worker thread.
- **An OTLP request that is cancelled stays in the body budget until its write has ended**, so
  `NOVA_SERVE_MAX_INFLIGHT_BODY_BYTES` limits such writes too. The operator guide says what bounds
  the OTLP routes.
