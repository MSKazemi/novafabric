---
section: Security
---

- **The maker-checker verifier refuses a proposal that was signed for another capsule.** Called
  without the capsule directory, `verify_sod()` never compared the signed `capsule_id`, so an approved
  proposal copied under another run id verified there. It now fails with exit code 10.
  `nova seal verify` and the server routes already compared the capsule's content.
