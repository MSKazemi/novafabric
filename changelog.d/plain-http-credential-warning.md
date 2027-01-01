---
section: Security
---

- **`nova server revoke-token`, `flush-jwks-cache` and the Python client report a credential sent
  over plain HTTP to another host** *(experimental)*. The commands warn on stderr, and the client
  logs a warning. The request is still sent; use an `https://` URL.
