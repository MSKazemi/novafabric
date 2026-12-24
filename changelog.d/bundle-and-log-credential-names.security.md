---
section: Security
---

- **Support bundles and server logs mask every credential parameter name a capsule masks** (works
  today). Support bundles, `nova serve` log lines and SIEM exports now mask
  `client_assertion` after `?`, `&` or `#`, a listed value past a comma, a parameter in a URL fragment
  or after a JSON-escaped `&`, and a nested name with percent-encoded brackets
  (`user%5Bpassword%5D=`) that opens a form body. The access logs of `nova serve` and
  `nova server` now also mask names such as `sig`, `signature`, `passwd`, `access_key` and
  `client_assertion`, and nested names such as `user[password]`. Check bundles, exports and access
  logs made by an earlier release before you pass them on.
