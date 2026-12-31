---
section: Security
---

- **The token labels `dashboard-link` and `topology-viewer` are reserved** *(experimental)*. An
  admin token issued with one of them was revoked by `nova serve --end-sessions`. Issuing one is
  now refused; a token that already has such a label should be replaced.
