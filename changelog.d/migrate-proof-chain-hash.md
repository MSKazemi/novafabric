---
section: Fixed
---

- **`nova migrate` no longer leaves `redaction-proof.json` with a `chain_hash` that does not match
  it.** It rewrote the proof's `schema_version` and kept the old hash. It now writes a new hash when
  the old one checked out. A proof that did not check out, has no hash, repeats a JSON key or carries
  a `signature` is copied byte for byte, stays at `0.1.0`, and the command warns. A copy migrated by
  an earlier version keeps the mismatch: migrate the source again.
