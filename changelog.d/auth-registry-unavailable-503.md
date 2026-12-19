---
section: Changed
---

- **`nova server` answers 503 `registry_unavailable`, with `Retry-After`, when its registry cannot
  be read during a credential or role check.** Before, such a failure was a 500, a 401 (SCIM and
  revocation checks) or a 403 (workspace bindings and role bindings). Access is refused as before;
  clients should retry instead of treating it as a bad credential.
