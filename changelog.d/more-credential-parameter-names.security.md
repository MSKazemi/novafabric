---
section: Security
---

- **More credential parameter names are masked in capsules** (works today): `passwd`, `pwd`,
  `passphrase`, `password_confirmation`, `confirm_password`, `current_password`, `new_password`,
  `old_password`, `session_token`, `client_assertion`, `private_key`, `secret_key` and
  `x-goog-credential`, flat or nested, in recorded request URLs and in other captured text
  (rule `url-credential`, pack 0.12.3).
  Capsules already written are unchanged: if a captured workload sent a credential under one of
  these names, check its capsules before you share them, and rotate the credential.
