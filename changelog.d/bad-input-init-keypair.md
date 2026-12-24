---
section: Fixed
---
- **`nova init` no longer reports "Already initialized" for a key pair that does not work** (works
  today). A damaged public key, the public key of another pair and a private key that is not Ed25519
  exit 1 with what to do; a missing public key is written again from the private one. A symbolic
  link to nothing at the key's name gave a traceback, also with `--force`. A public key whose
  private half is gone is moved to `keys/archive/<UTC>/` instead of being overwritten, so the
  bundles it verifies stay verifiable.
