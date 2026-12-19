---
section: Fixed
---

- **The seal check before a delete counts a name that is not a single directory name as sealed.**
- **The verify route reports an unusable `unseal-record.json` with a fixed message**; `nova verify`
  still says why it cannot be used.
