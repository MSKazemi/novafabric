---
section: Security
---

- **`nova server` no longer tells a `writer` or `auditor` where it keeps evidence bundles.** `POST /v0/evidence`
  and `GET /v0/evidence/{bundle_id}` answered `bundle_path` with an absolute directory on the server. Only an
  `admin` now receives it; every other role is given the bundle's file name, and `/download` serves the same
  bundle as before.
