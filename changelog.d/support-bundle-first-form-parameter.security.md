---
section: Security
---

- **Support bundles, `nova serve` logs and SIEM exports mask the first parameter of a form body** (works
  today; redaction ruleset `v17`). In `user[password]=x&a=1` and `client_assertion=x` the value was kept
  when nothing such as `?` or `&` stood before the name. `client_assertion` is now masked wherever it
  stands. A nested name is masked when another parameter follows it or its value looks like a secret;
  `user[password]=x` alone is still kept, because it may be code. Check bundles and exports made by an
  earlier release before you pass them on.
