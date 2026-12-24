---
section: Security
---

- **`nova export-evidence` stages in the evidence folder, and a run deletion names what is staged**
  (works today). The command now keeps its working copy in `.export-staging/` (mode `0700`) inside the
  evidence folder, as the server exports do, and removes what a killed export left there. If that folder
  cannot be used, it uses the system's temporary folder and says so on stderr. Deleting a run reports
  `evidence-export-staging` under `not_erased` when a staged copy holds, or may hold, that run.
