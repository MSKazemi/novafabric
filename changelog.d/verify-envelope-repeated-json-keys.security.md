---
section: Security
---

- **`nova verify-envelope` refuses an envelope that names a key twice** (works today). Two readers
  could keep different values. It fails the check with exit code 1. A signed approval that does the
  same is refused too, by `--approval` and by `nova incident handover`.
