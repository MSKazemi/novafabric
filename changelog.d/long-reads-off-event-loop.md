---
section: Fixed
---

- **`nova serve` keeps answering while it reads the audit log or looks up a run for a compliance
  export** *(experimental)*. `GET /api/audit` and the run lookup of
  `POST /api/compliance/export/{kind}` ran on the event loop, so every other request waited.
