---
section: Added
---

- **`nova verify --strict --ledger-pubkey <pem>` (experimental).** Lists `.ledger/` as a verified
  post-seal attachment instead of a file the seal does not cover, when the checkpoint names this
  capsule's seal, its signature verifies with the key and every file under `.ledger/` is one the
  checkpoint names, unchanged since `nova ledger anchor`. In every other case, and without the
  option, output and exit codes are as before.
