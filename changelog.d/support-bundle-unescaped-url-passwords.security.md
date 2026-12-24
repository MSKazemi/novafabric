---
section: Security
---

- **Support bundles mask more URL passwords that are not escaped** (works today, ruleset `v16`).
  A password holding `/`, `?` or `#` in a `redis://`, `mongodb://`, `amqp://`, `https://` or any
  other URL, and one holding a space or a quote in any URL but an `http(s)` or `ws(s)` one, was
  left in full or in part in log lines and configuration values. The same rules mask the
  error log of `nova serve`, its audit log and SIEM audit exports. An `@` after a `host:port` on the same line
  can now hide the text between them. Check bundles already shared for such an address, and
  change the password.
