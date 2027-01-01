---
section: Changed
---

- Without `--json`, and when the hash matches, `nova safety-case verify` now says that `case_hash`
  is a self-hash, not a signature, and that authenticity comes from the capsule seal, which `nova
  verify <capsule>` checks.
