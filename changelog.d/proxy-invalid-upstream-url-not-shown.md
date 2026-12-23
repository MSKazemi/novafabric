---
section: Security
---

- **`nova api-proxy` and `nova mcp-proxy` no longer echo an upstream URL that does not parse.** A URL
  without a scheme, or with a password that is not percent-encoded, could be printed or recorded with
  part of the password. It is now refused without being shown.
