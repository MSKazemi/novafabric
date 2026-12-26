---
section: Security
---

- **A few more forms of a secret are masked** (ruleset `v27`, experimental). In support bundles,
  `nova serve` records and SIEM exports: the rest of an `sk-` key split by apostrophes when `:` or
  `=` follows it or more apostrophes stand in it, and a quoted value that starts with the other
  quote (`token="'…"`), when four characters follow that quote with no space, quote or one of
  `()[]{}<>;,+` among them (`token="'a,…"` stays readable). The audit log of `nova serve` also masks the value under a camel-case key
  such as `accessToken`, `clientSecret` or `dbPass`. Capsules, bundles and records written before
  are not changed. The guides state what is still not covered.
