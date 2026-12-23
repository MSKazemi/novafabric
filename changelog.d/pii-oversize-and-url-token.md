---
section: Security
---

- **A token alone in an `http(s)` URL (`https://<token>@host`) is now redacted**, by the capture
  secret scanner (rule `url-token-userinfo`, pack 0.10.0) and by support bundles (ruleset `v10`).
  It must be 20 or more letters, digits, `_` or `-` with at least one letter and one digit, so
  `git@host`, `ssh://git@host` and short user names are unchanged. A long user name that mixes
  letters and digits is redacted too. Shorter tokens and tokens with `.`, `~` or `%` are not covered.
- **`nova capture --pii-subject` now reports a text file over 64 MiB that it does not protect**
  (experimental): a warning, and a `masker_errors[]` entry in `redaction-proof.json` with
  `reason: oversize` and the new `action_taken: none`. The file is unchanged, as before. A validator
  from an earlier release rejects a proof that holds such an entry.
