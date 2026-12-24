---
section: Security
---

- **Support bundles, `nova serve` error logs and SIEM exports mask a secret after an arrow** (works today; redaction
  ruleset `v20`). In a line such as `:password => "x"`, `[password] => x`, `password -> x`, `password := x` or
  `password == x`, as Ruby, PHP and other tools print it, the value stayed, and with `=>`, `:=` and `==` the line
  still looked masked. Earlier releases have the same gap, so check bundles and exports made by one before you pass
  them on.
