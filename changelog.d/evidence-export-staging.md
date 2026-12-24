---
section: Security
---

- **An evidence export that is killed no longer leaves a copy of the capsule in the temporary
  folder** (works today). The dashboard's exports, `POST /v0/evidence` and `nova export-evidence`
  work in `.export-staging/` (readable by its owner only) inside the evidence folder, and the next
  export removes what a killed one left. If that folder cannot be used, `nova export-evidence` uses
  the system's temporary folder and says so on stderr. Deleting a run reports
  `evidence-export-staging` under `not_erased` when a staged copy holds, or may hold, that run.
- **`nova export-evidence --timestamp` writes its new copy under a random private name** and never
  follows a link (experimental).
