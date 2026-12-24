---
section: Fixed
---

- **The dashboard's single-run evidence export now writes to `NOVAFABRIC_EVIDENCE_DIR` when it is set**
  (works today), as the evidence cart export does. Before, it always wrote to
  `$NOVAFABRIC_HOME/evidence`, so the bundle did not appear in the Evidence tab of a server with the
  variable set, such as the Docker Compose one. Bundles written there earlier are not moved.
