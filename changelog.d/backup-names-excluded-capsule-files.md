---
section: Fixed
---

- **`nova backup create` says which capsule files it leaves out.** Files named like keys or secrets
  (`*.pem`, `*.key`, `.env`, server tokens, `keys/`) were dropped while coverage read
  `capsules: included`. The new `capsule-files-excluded` coverage row counts and names them.
