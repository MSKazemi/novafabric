---
section: Security
---

- **Object-store errors no longer show a password that is part of the endpoint URL** (works today).
  `nova rebuild-metadata-db`, `nova backup create --profile manifest` and `nova restore` leave out the S3 client's own
  text when `NOVA_S3_ENDPOINT_URL` holds user info, a query or a fragment. For any other endpoint the text is unchanged.
- **An API key whose stored expiry cannot be read, or has no time zone, is refused with 401** (works today). `nova server`
  answered 503. Rotating such a key answers 422 and creates no new one. A stored time of last use that cannot be read no
  longer refuses the key; it is replaced.
