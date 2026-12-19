---
section: Fixed
---

- **The Python exporters do not write over a sealed file.** An exporter given a path that a
  capsule's seal covers, directly or through a link, raises `SealedCapsuleError` and writes nothing.
  Any other path in a sealed capsule is written, with one logged warning that the seal does not
  cover it.
