---
section: Security
---

- **Browser response headers and cache keys are tighter (experimental).** `nova server` now sends the
  same security headers as `nova serve`, with a policy that loads and runs nothing, and
  `Strict-Transport-Security` over TLS on a non-loopback name. On both, an answer to a request that
  carries a token or a session is not stored by the browser unless the route names its own cache
  policy, and the dashboard reads that may be kept are keyed on the credential. The refusal for a
  query-string token carries the security headers too, and log redaction covers more parameter names.
