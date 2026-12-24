---
section: Security
---

- **A quoted value under a secret-like key is redacted whole.** The line rules used by
  `nova support-bundle`, the `nova serve` audit log and error log lines, and the SIEM export replaced
  only the first word of a value such as `password="two words"`. The redaction ruleset is now `v8`.
  Check bundles and exports made by an earlier release before you pass them on.
