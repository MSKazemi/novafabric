---
section: Security
---

- **A quoted value that starts with a space is redacted in support bundles** (works today; redaction ruleset `v21`), such as
  `password=" x"` or `password => " x"`. It was kept in clear when the name had no quotes. The `nova serve` audit and error
  log lines and SIEM exports use the same rules. Check bundles and exports made by an earlier release before you pass them on.
