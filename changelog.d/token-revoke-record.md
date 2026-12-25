---
section: Fixed
---

- **The dashboard audit record of a token revocation no longer names a command.** It named
  `nova server revoke-token <fingerprint>`, which takes a `nova server` token id and answered
  "not found". The revocation itself was effective. Records already written keep the old text.
