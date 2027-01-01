---
section: Security
---

- **A credential sent over plain HTTP to another host is now reported** *(experimental)*.
  `nova server revoke-token` and `flush-jwks-cache` warn on stderr, and the Python client logs a
  warning. The request is still sent; use an `https://` URL.
