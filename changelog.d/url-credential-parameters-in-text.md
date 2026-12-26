---
section: Security
---

- **A credential in a URL query is now masked in error messages and other captured text too (works
  today).** A new scanner rule, `url-credential`, masks a value of 8 characters or more named by one
  of the parameters listed in [the FAQ](docs/faq.md#what-does-the-secret-scan-not-catch). The secret
  rule pack of this release is 0.15.4 with 36 rules, and the redaction ruleset of support bundles is
  `v24`; v0.122.0 had 0.9.0 and `v7`.
- **More query parameters are masked in recorded request URLs** and support bundles, such as
  `subscription-key`, `client_secret`, `password`, and `code` when its value is 16 characters or
  more. Capsules already written are unchanged: check any that called such a URL, and rotate the
  credential.
