---
section: Security
---

- **`nova mcp-proxy` and `nova api-proxy` no longer quote a request header they cannot send**
  (works today). The `502` answer, the call record and the log now say that the request could not
  be sent and to check its headers, with the error type. Records already written are unchanged.
