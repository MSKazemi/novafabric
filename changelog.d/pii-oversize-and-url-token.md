---
section: Security
---

- **A token alone in an `http(s)` URL (`https://<token>@host`) is now redacted**, by the capture
  secret scanner (rule `url-token-userinfo`, pack 0.10.0) and by support bundles (ruleset `v10`).
  It must be 20 or more letters, digits, `_` or `-` with at least one letter and one digit, so
  `git@host`, `ssh://git@host` and short user names are unchanged. A long user name that mixes
  letters and digits is redacted too. Shorter tokens and tokens with `.`, `~` or `%` are not covered.
- **`nova capture --pii-subject` no longer keeps a text file over 64 MiB unprotected**
  (experimental). Its content is replaced by a marker in the capsule, capture warns, and
  `redaction-proof.json` records a `masker_errors[]` entry (`reason: oversize`,
  `action_taken: drop`). Before, the file was kept with its PII in plaintext and no record. The
  workload and its own files are not affected.
