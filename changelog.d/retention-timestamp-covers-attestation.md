---
section: Fixed
---

- **`nova export-retention` no longer marks a timestamp `complete` when the token is not for that
  bundle.** A token that does not carry the digest of `attestations/run.intoto.json` is now
  `partial`. The TSA signature is still not checked; use `openssl ts -verify`.
