---
section: Fixed
---

- **A capsule whose stored media file had a secret masked now passes `nova validate`.** With `--capture-media`,
  the secret scan rewrote a text blob under `outputs/` (or dropped a binary one) but the media reference and the
  manifest kept the old SHA-256 and size. A masked blob is now stored under the hash of its masked bytes, and a
  dropped one leaves a reference with `blob_ref: null` that keeps the original hash and size; both are marked
  `redacted: true`. A mocked replay does not compare a request whose stored media was masked. Capsules already
  written are not changed, and `nova redact` does not update media references.
