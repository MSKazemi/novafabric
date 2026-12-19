---
section: Fixed
---

- **The dashboard's audit bundle now refuses what `nova audit bundle` refuses.** A capsule
  whose seal fails verification makes `POST /api/compliance/audit/bundle` answer 409, files no
  seal covers are left out, and linked files are not followed. The archive now holds the
  capsule files as `capsules/<id>/<path>`, as the CLI's does (it used a flat `evidence/`
  folder), and the answer lists the report's `findings`.
