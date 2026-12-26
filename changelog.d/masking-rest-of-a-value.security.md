---
section: Security
---

- **The rest of a secret value is masked in more places** (rule pack `0.15.3`, ruleset `v23`,
  experimental): when a secret rule took only the start of a value after a name, the remainder is
  now masked too, as are the parts of a `Bearer` credential after a `:`. In support bundles, `nova
  serve` records and SIEM exports, a very short first word after a password or secret name no longer
  leaves the following word readable when that word holds a digit or a sign. Capsules and bundles
  written before are not changed.
