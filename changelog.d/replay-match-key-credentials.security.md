---
section: Security
---

- **The replay match key of a generic-wire call leaves out every known credential parameter**
  (experimental). The digest stored in `io.novafabric.wire.request` left out nine query parameter
  names and `x-amz-*` only. A `password`, `client_secret` or `subscription-key` in the query was
  covered by the stored digest, and once it was rotated the recorded call no longer matched in a
  mocked replay. New recordings use the same list as the recorded-URL mask, flat and nested
  (`user[password]`), and say so with `v: 2`. `code` and a pagination cursor (`page[token]`) stay in
  the digest, so a replay never serves one page for another. Capsules recorded before match exactly as they did
  and are not rewritten. An older NovaFabric refuses a new recording of such a call with
  `wire_request_mismatch`; every other call still matches there. A credential in the request body
  is still covered by the digest.
