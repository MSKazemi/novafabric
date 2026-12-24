---
section: Security
---

- **Redaction ruleset `v14` reads a percent-encoded parameter name** (works today). A value after
  `?pass%77ord=` or `&%74oken=` was written to support bundles, `nova serve` log lines and SIEM
  exports unchanged. Check bundles and exports made by an earlier release before you pass them on.
