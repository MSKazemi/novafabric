---
section: Fixed
---

- **`nova eval import-inspect` no longer changes files a capsule's seal covers.** It exits non-zero
  and writes nothing when the import would change one, or when the seal cannot say what it covers.
  Other files it adds are reported as added after sealing.
