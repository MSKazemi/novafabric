---
section: Security
---

- **Masking: an `sk-` key split by an apostrophe is replaced also when its rest reads like the name
  of a secret** (ruleset `v32`, experimental): the rest holds a word such as `key` or `token` and
  `:`, `=`, `>` or a bracket follows. The whole line is replaced, so a name with a value of its own
  on that line is no longer shown either. This applies to support bundles, `nova serve` records and
  log lines and SIEM exports, not to what capture writes in a capsule.
