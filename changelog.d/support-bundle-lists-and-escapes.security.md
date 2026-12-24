---
section: Security
---

- **Support bundles, `nova serve` error logs and SIEM exports mask more forms of a secret in a line of text**
  (works today; redaction ruleset `v20`). These kept it: a list or an object under a secret-like key
  (`{"tokens": ["…"]}`), JSON inside a JSON string (`{\"password\": \"…\"}`), a provider key, a JSON Web Token,
  `Bearer` or `Basic` right after an escape (`%2FAKIA…`, `\x00AKIA…`) or a terminal colour code, the part of a
  value after an apostrophe (`?token=it's…`), a quoted parameter after an unquoted secret
  (`token=x&password="y"`), and an OAuth `code` that opens a quoted form body (`b'code=…'`). The access log
  filter of `nova serve` also reads a parameter after a JSON-escaped `&` (`\u0026token=…`). Earlier releases
  have the same gaps, so check bundles and exports made by one before you pass them on.
