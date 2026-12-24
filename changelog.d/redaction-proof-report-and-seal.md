---
section: Fixed
---

- **A redaction proof report no longer sits beside the seal of an earlier report.** `nova subject-proof --output`
  replaces the report in one step and removes the previous `.seal.json` before writing it, so when sealing fails or
  NovaSeal is no longer configured the new report is left unsealed.
