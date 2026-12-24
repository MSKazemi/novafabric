---
section: Security
---

- **The replay match key of a generic-wire call leaves out every known credential parameter**
  (experimental). The digest stored in `io.novafabric.wire.request` covered a `password` or
  `client_secret` in the query, so a call no longer matched after a rotation. New recordings say so
  with `v: 2`; capsules recorded before match exactly as they did. An older NovaFabric refuses a new
  recording of such a call with `wire_request_mismatch`. A credential in the request body is still
  covered.
