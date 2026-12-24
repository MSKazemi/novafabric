---
section: Security
---

- **The maker-checker verifier always checks which capsule a proposal was signed for**
  (experimental). `verify_sod()` called without the capsule directory now compares the signed
  `capsule_id` too, and fails with exit code 10. `nova seal verify` and the server routes already
  did.
