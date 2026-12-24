---
section: Security
---

- **Support bundles, `nova serve` error logs and SIEM exports mask more forms of a secret in a line of text** (works
  today; redaction ruleset `v20`). These kept it: a list or an object under a secret-like key
  (`{"tokens": ["…"]}`), JSON inside a JSON string (`{\"password\": \"…\"}`), a provider key right after an
  escape (`%2FAKIA…`), and the part of a value after an apostrophe (`?token=it's…`). The access log filter of
  `nova serve` also reads a parameter after a JSON-escaped `&` (`\u0026token=…`). Earlier releases have the same
  gaps, so check bundles and exports made by one before you pass them on.
