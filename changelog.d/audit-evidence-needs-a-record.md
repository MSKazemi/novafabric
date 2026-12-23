---
section: Fixed
---

- **A garbage or torn evidence file no longer scores an audit control as covered.** `nova audit`
  requires at least one JSON object record in the model-call, tool-permission, tool-call or lineage
  file; file size alone counted before, so a score can drop.
