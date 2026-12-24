---
section: Security
---

- **Support bundles, `nova serve` error logs and SIEM exports mask the `auth` URL parameter** (works today; redaction
  ruleset `v18`). The value of `?auth=…` was kept, also when written `auth[]=` or with percent-encoded letters, and
  so was that of a repeated `code[]=`. The names now come from the list a capsule is masked by. Check bundles
  and exports made by an earlier release before you pass them on.
