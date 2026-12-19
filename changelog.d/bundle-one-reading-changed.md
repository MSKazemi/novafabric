---
section: Changed
---

- **A bundle rewritten by another tool no longer verifies.** An archive with a ZIP comment, extra
  fields, data descriptors or other bytes NovaFabric does not write fails verification with a short
  reason; export the bundle again.
