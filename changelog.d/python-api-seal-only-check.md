---
section: Fixed
---

- **The Python API guide says what the seal-only checks leave out.** `seal.verify()` and `verify_seal_dir()` check the
  signature, timestamp and log entry but not the capsule's files. The guide now points to `verify_capsule()`, which
  checks the files too, as `nova verify` does.
