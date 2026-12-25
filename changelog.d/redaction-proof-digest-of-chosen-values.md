---
section: Security
---

- **`redaction-proof.json` no longer records a plain SHA-256 of bytes that held a password.** Where a
  redacted value is one a person chose (such as a URL password), that target's
  `hash_before_redaction` is now an opaque value under a key that is never stored, as `match_hash`
  already is. Such a target can no longer be compared with a copy of the original file. Targets with
  no finding, or only machine-issued keys, are unchanged, and so is the format. Capsules already
  recorded are not rewritten.
