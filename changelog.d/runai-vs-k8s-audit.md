---
section: Added
---

- **Run:ai records compared with the Kubernetes audit log (documentation, experimental).** The
  [Run:ai guide](docs/integrations/runai.md) lists what each signed statement records about the same
  action, where the two can disagree and what each verifier then says; a test runs both importers on
  synthetic records and checks the tables. No NovaFabric check compares the two statements, so both
  can be `PASS` while they disagree. Run:ai's documentation says workload submissions are not audited.
