---
section: Security
---

- **A credential in a URL query is now masked in error messages and other captured text too
  (works today).** `?api-key=…` in an exception message reached `outputs/stderr.txt` in clear.
  A new scanner rule, `url-credential` (pack 0.12.0, 31 rules), masks a value of 8 characters
  or more named by one of the credential parameters listed in
  [the FAQ](docs/faq.md#what-does-the-secret-scan-not-catch). A binary artifact with a match is
  left out of the capsule.
- **More query parameters are masked in recorded request URLs.** `subscription-key`,
  `auth_token`, `client_secret`, `password`, `x-api-key`, `access_key`, and `code` when its
  value is 16 characters or more. Capsules already written are unchanged: check any that
  called such a URL, and rotate the credential.
- Support bundles: a `code` URL query value of 16 characters or more is redacted (ruleset v12).
